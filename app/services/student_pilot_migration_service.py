"""Student identity pilot migration — legacy @mvsu.edu -> @students.mvsu.edu.

Phase 4 of docs/FUTURE-STUDENTS-DOMAIN-PILOT.md: migrate an existing legacy
student account to the pilot identity scheme (``jsmith1@students.mvsu.edu``)
while keeping the old @mvsu.edu address as a secondary smtp alias so mail to
the old address still delivers. Sign-in is always the new assigned UPN.
"""

from __future__ import annotations

from typing import Any, Callable

from app.ad.client import ADClient, build_ad_config, excluded_ous_from_config
from app.audit.logger import ImportJob, build_audit_logger
from app.config import get_settings, load_yaml_config, project_root
from app.documents.student_sso import StudentSsoDocumentService
from app.transform.names import primary_first_name, primary_last_name, sanitize_account_part
from app.transform.proxy import expected_proxy_addresses, merge_proxy_addresses

DEFAULT_PILOT_DOMAIN = "students.mvsu.edu"
DEFAULT_NUMBER_START = 1
MAX_ALLOCATE_ATTEMPTS = 500


def pilot_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Read the student_identity_pilot block with safe defaults."""
    cfg = config.get("student_identity_pilot", {}) or {}
    domains = config.get("domains", {}) or {}
    sam_cfg = config.get("sam_account", {}) or {}
    return {
        "domain": str(cfg.get("domain") or DEFAULT_PILOT_DOMAIN).strip().lstrip("@").lower(),
        "legacy_domain": str(cfg.get("legacy_domain") or domains.get("student") or "mvsu.edu")
        .strip()
        .lstrip("@")
        .lower(),
        "number_start": int(cfg.get("number_start", DEFAULT_NUMBER_START)),
        "migration_enabled": bool(cfg.get("migration_enabled", True)),
        "allowlist_ids": [str(item).strip() for item in (cfg.get("allowlist_ids") or []) if str(item).strip()],
        "sam_max_length": int(sam_cfg.get("max_length", 20)),
    }


def build_pilot_local_base(given_name: str, surname: str) -> str:
    """Pilot local-part base: first initial + primary surname (``jsmith``)."""
    first = sanitize_account_part(primary_first_name(given_name))
    last = sanitize_account_part(primary_last_name(surname))
    if not first or not last:
        raise ValueError("Given name and surname are required for the pilot identity")
    return f"{first[0]}{last}"


def pilot_local_candidate(base: str, number: int, *, max_length: int = 20) -> str:
    """``{base}{n}`` truncating the surname portion so trailing digits survive."""
    digits = str(number)
    limit = max(1, max_length - len(digits))
    return f"{base[:limit]}{digits}"


def allocate_pilot_local(
    base: str,
    is_taken: Callable[[str], bool],
    *,
    number_start: int = DEFAULT_NUMBER_START,
    max_length: int = 20,
) -> str:
    """First free ``{base}{n}`` starting at number_start."""
    for number in range(number_start, number_start + MAX_ALLOCATE_ATTEMPTS):
        candidate = pilot_local_candidate(base, number, max_length=max_length)
        if not is_taken(candidate):
            return candidate
    raise ValueError(f"No free pilot identity found for base '{base}' after {MAX_ALLOCATE_ATTEMPTS} attempts")


def _address_domain(value: str) -> str:
    return value.rpartition("@")[2].strip().lower() if "@" in value else ""


def _is_student(user: dict[str, Any], config: dict[str, Any]) -> tuple[bool, str]:
    """Positive student signal required: extensionAttribute1 or the student OU."""
    ext1 = str(user.get("extension_attribute1") or "").strip().lower()
    if ext1 == "student":
        return True, ""
    if ext1:
        return False, f"Not a student account (extensionAttribute1 is '{user.get('extension_attribute1')}')"
    student_ou = str((config.get("ous") or {}).get("student") or "").strip().lower()
    ou = str(user.get("ou") or "").strip().lower()
    if student_ou and student_ou in ou:
        return True, ""
    return False, "Cannot confirm student account (no extensionAttribute1 and not in the student OU)"


def check_migration_eligibility(user: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Is this account a legacy @mvsu.edu student that can move to the pilot domain?

    Pure logic — safe to call on any user-detail dict. Returns a dict the UI can
    render directly: eligible flag, blocking reasons, and the qualifying address.
    """
    cfg = pilot_settings(config)
    reasons: list[str] = []

    if not cfg["migration_enabled"]:
        reasons.append("Pilot migration is disabled (student_identity_pilot.migration_enabled)")

    if user.get("cloud_only") or not str(user.get("distinguished_name") or "").strip():
        reasons.append("An on-premises AD account is required")

    is_student, student_reason = _is_student(user, config)
    if not is_student:
        reasons.append(student_reason)

    upn = str(user.get("user_principal_name") or "").strip()
    mail = str(user.get("mail") or "").strip()
    pilot_domain = cfg["domain"]
    legacy_domain = cfg["legacy_domain"]

    legacy_address = ""
    if pilot_domain in (_address_domain(upn), _address_domain(mail)):
        reasons.append(f"Already on the pilot domain @{pilot_domain}")
    else:
        for candidate in (upn, mail):
            if _address_domain(candidate) == legacy_domain:
                legacy_address = candidate
                break
        if not legacy_address:
            reasons.append(f"No legacy @{legacy_domain} UPN or mail address")

    if not str(user.get("given_name") or "").strip() or not str(user.get("surname") or "").strip():
        reasons.append("Given name and surname are required to derive the pilot identity")

    allowlist = cfg["allowlist_ids"]
    if allowlist:
        ext3 = str(user.get("extension_attribute3") or "").strip()
        if ext3 not in allowlist:
            reasons.append("ID is not in the pilot allowlist (student_identity_pilot.allowlist_ids)")

    return {
        "eligible": not reasons,
        "enabled": cfg["migration_enabled"],
        "reasons": reasons,
        "pilot_domain": pilot_domain,
        "legacy_domain": legacy_domain,
        "legacy_address": legacy_address,
    }


def build_migration_plan(
    user: dict[str, Any],
    *,
    new_local: str,
    pilot_domain: str,
) -> dict[str, Any]:
    """Dry-run/live plan: new UPN/mail/SAM plus legacy alias preservation."""
    old_upn = str(user.get("user_principal_name") or "").strip()
    old_mail = str(user.get("mail") or "").strip()
    old_sam = str(user.get("sam_account_name") or "").strip()

    new_mail = f"{new_local}@{pilot_domain}"
    new_upn = new_mail
    new_sam = new_local

    legacy_aliases: list[str] = []
    seen: set[str] = {new_mail.casefold()}
    for old_address in (old_mail, old_upn):
        key = old_address.casefold()
        if not old_address or "@" not in old_address or key in seen:
            continue
        legacy_aliases.append(f"smtp:{old_address.lower()}")
        seen.add(key)

    expected = expected_proxy_addresses(
        new_mail,
        new_upn,
        onmicrosoft_domain="",
        keep_aliases=legacy_aliases,
    )
    proxy_after = merge_proxy_addresses(
        list(user.get("proxy_addresses") or []),
        expected,
        mail=new_mail,
        upn=new_upn,
        sam=new_sam,
    )

    return {
        "old": {
            "user_principal_name": old_upn,
            "mail": old_mail,
            "sam_account_name": old_sam,
        },
        "new": {
            "user_principal_name": new_upn,
            "mail": new_mail,
            "sam_account_name": new_sam,
        },
        "legacy_aliases": legacy_aliases,
        "proxy_addresses_after": proxy_after,
    }


class StudentPilotMigrationService:
    """Migrate a single legacy student account to the pilot identity scheme."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())

    def _ad_client(self) -> ADClient:
        if not self.settings.ad_bind_user or not self.settings.ad_bind_password:
            raise ValueError(
                "AD credentials are not configured. Copy .env.example to .env and set AD_BIND_USER / AD_BIND_PASSWORD."
            )
        ad_config = build_ad_config(self.config)
        return ADClient(
            ad_config,
            self.settings.ad_bind_user,
            self.settings.ad_bind_password,
            deprioritize_ous=excluded_ous_from_config(self.config),
        )

    def migrate(self, user_dn: str, *, dry_run: bool = True, run_adsync: bool = False) -> ImportJob:
        self.reload_config()
        cfg = pilot_settings(self.config)
        adsync_result = None

        with self._ad_client() as client:
            before = client.get_user_detail(user_dn)
            eligibility = check_migration_eligibility(before, self.config)
            if not eligibility["eligible"]:
                raise ValueError(
                    "Account is not eligible for pilot migration: " + "; ".join(eligibility["reasons"])
                )

            base = build_pilot_local_base(before.get("given_name", ""), before.get("surname", ""))

            def is_taken(local: str) -> bool:
                existing = client.find_user_by_sam(local)
                if existing and existing.dn.casefold() != user_dn.casefold():
                    return True
                existing = client.find_user_by_mail(f"{local}@{cfg['domain']}")
                if existing and existing.dn.casefold() != user_dn.casefold():
                    return True
                return False

            new_local = allocate_pilot_local(
                base,
                is_taken,
                number_start=cfg["number_start"],
                max_length=cfg["sam_max_length"],
            )
            plan = build_migration_plan(before, new_local=new_local, pilot_domain=cfg["domain"])

            job = self.audit.create_job(
                dry_run=dry_run, source_files=[], run_type="user_pilot_migration", target_ou=""
            )
            row: dict[str, Any] = {
                "action": "MIGRATE_STUDENT_PILOT",
                "distinguished_name": user_dn,
                "user_type": "student",
                "student_id": before.get("extension_attribute3", ""),
                "extension_attribute1": before.get("extension_attribute1", ""),
                "extension_attribute3": before.get("extension_attribute3", ""),
                "given_name": before.get("given_name", ""),
                "surname": before.get("surname", ""),
                "display_name": before.get("display_name", ""),
                "sam_account_name": plan["new"]["sam_account_name"],
                "mail": plan["new"]["mail"],
                "user_principal_name": plan["new"]["user_principal_name"],
                "plan": plan,
                "eligibility": eligibility,
            }
            ldap_changes = {
                "userPrincipalName": plan["new"]["user_principal_name"],
                "mail": plan["new"]["mail"],
                "sAMAccountName": plan["new"]["sam_account_name"],
            }
            if dry_run:
                row["status"] = "DRY_MIGRATE"
                row["messages"] = [
                    f"Would migrate identity to {plan['new']['user_principal_name']} "
                    f"and keep {len(plan['legacy_aliases'])} legacy alias(es)"
                ]
            else:
                steps: list[dict[str, Any]] = []
                try:
                    client.update_user_attributes(user_dn, ldap_changes)
                    steps.append({"step": "update_attributes", "status": "OK", "changes": ldap_changes})
                    client.set_proxy_addresses(user_dn, plan["proxy_addresses_after"])
                    steps.append(
                        {"step": "set_proxy_addresses", "status": "OK", "after": plan["proxy_addresses_after"]}
                    )
                    row["status"] = "MIGRATED"
                    row["messages"] = [
                        f"Identity migrated to {plan['new']['user_principal_name']}; "
                        f"legacy address kept as secondary alias"
                    ]
                except Exception as exc:
                    row["status"] = "FAILED"
                    row["messages"] = [str(exc)]
                row["steps"] = steps
            self.audit.append_event(job, row)

        if run_adsync and not dry_run:
            from app.services.import_service import ImportService

            try:
                adsync_result = ImportService().run_adsync()
            except Exception as exc:
                adsync_result = {"status": "failed", "message": str(exc)}

        job.adsync = adsync_result
        StudentSsoDocumentService(self.config, self.audit).generate_for_job(job)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job
