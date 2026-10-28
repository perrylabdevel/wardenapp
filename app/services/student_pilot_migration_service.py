"""Student identity pilot migration — legacy @mvsu.edu -> @students.mvsu.edu.

Phase 4 of docs/FUTURE-STUDENTS-DOMAIN-PILOT.md: migrate an existing legacy
student account to the pilot identity scheme (``jsmith1@students.mvsu.edu``)
while keeping the old @mvsu.edu address as a secondary smtp alias so mail to
the old address still delivers. Sign-in is always the new assigned UPN.
"""
from __future__ import annotations

from typing import Any, Callable

from app.audit.logger import ImportJob
from app.audit.pilot_reservations import PilotReservationStore
from app.documents.student_sso import StudentSsoDocumentService
from app.transform.names import primary_first_name, primary_last_name, sanitize_account_part
from app.transform.proxy import expected_proxy_addresses, merge_proxy_addresses
from app.services.base import ConfigBackedService

DEFAULT_PILOT_DOMAIN = "students.mvsu.edu"
DEFAULT_NUMBER_START = 1
MAX_ALLOCATE_ATTEMPTS = 500
#: Accounts per batch migration. Higher than user_editor.bulk_max because the
#: whole student body moves this way, and the dry run reads every row first.
DEFAULT_BULK_MAX = 250

STATUS_NOT_ELIGIBLE = "NOT_ELIGIBLE"
STATUS_CONFLICT = "CONFLICT"
STATUS_NOT_NOTIFIED = "NOT_NOTIFIED"
STATUS_FAILED = "FAILED"
STATUS_DRY_MIGRATE = "DRY_MIGRATE"
STATUS_MIGRATED = "MIGRATED"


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
        # Same meaning as for imports (StudentPilotConfig): with this off the
        # allowlist marks the pilot cohort but no longer limits who may move.
        "allowlist_only": bool(cfg.get("allowlist_only", True)),
        "bulk_max": int(cfg.get("migration_bulk_max", DEFAULT_BULK_MAX) or 0),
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
    if allowlist and cfg["allowlist_only"]:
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


def plan_account_migration(
    client: Any,
    user_dn: str,
    config: dict[str, Any],
    *,
    store: PilotReservationStore,
    reservations: dict[str, dict[str, Any]],
    claimed: set[str],
) -> dict[str, Any]:
    """Work out where one account would move, without writing anything.

    Shared by the single migration, the batch, and the advance notice, so a
    notice names exactly the address a migration will later assign. Returns
    ``status`` "" with a ``plan`` when the account can move, or one of
    NOT_ELIGIBLE / CONFLICT with ``reason`` when it cannot.

    `claimed` is the local parts already handed out in this run, so two John
    Smiths in one selection do not both get ``jsmith1`` in a dry run.
    A reservation (an address a sent notice promised) is honoured exactly: if
    it has since been taken, the account is a CONFLICT, never silently given a
    different address than the one in the student's inbox.
    """
    cfg = pilot_settings(config)
    before = client.get_user_detail(user_dn)
    eligibility = check_migration_eligibility(before, config)
    result: dict[str, Any] = {"before": before, "eligibility": eligibility, "plan": None,
                              "reservation": None, "status": "", "reason": ""}
    if not eligibility["eligible"]:
        result["status"] = STATUS_NOT_ELIGIBLE
        result["reason"] = "; ".join(eligibility["reasons"])
        return result

    student_id = str(before.get("extension_attribute3") or "")
    reservation = store.for_account(user_dn, student_id, reservations)
    held = store.locals_held_by_others(user_dn, student_id, reservations)

    def is_taken(local: str) -> bool:
        key = local.casefold()
        if key in claimed or key in held:
            return True
        existing = client.find_user_by_sam(local)
        if existing and existing.dn.casefold() != user_dn.casefold():
            return True
        existing = client.find_user_by_mail(f"{local}@{cfg['domain']}")
        if existing and existing.dn.casefold() != user_dn.casefold():
            return True
        return False

    if reservation:
        new_local = str(reservation.get("local") or "")
        if is_taken(new_local):
            result["reservation"] = reservation
            result["status"] = STATUS_CONFLICT
            result["reason"] = (
                f"{new_local}@{cfg['domain']} was promised in notice job "
                f"{reservation.get('notice_job_id') or '?'} but is now used by another account. "
                "Re-send the notice to give this student a new address first."
            )
            return result
    else:
        base = build_pilot_local_base(before.get("given_name", ""), before.get("surname", ""))
        new_local = allocate_pilot_local(
            base,
            is_taken,
            number_start=cfg["number_start"],
            max_length=cfg["sam_max_length"],
        )
    claimed.add(new_local.casefold())
    result["reservation"] = reservation
    result["plan"] = build_migration_plan(before, new_local=new_local, pilot_domain=cfg["domain"])
    return result


def _migration_row(user_dn: str, planned: dict[str, Any]) -> dict[str, Any]:
    before = planned["before"]
    plan = planned["plan"] or {}
    new = plan.get("new") or {}
    reservation = planned.get("reservation") or {}
    return {
        "action": "MIGRATE_STUDENT_PILOT",
        "distinguished_name": user_dn,
        "user_type": "student",
        "student_id": before.get("extension_attribute3", ""),
        "extension_attribute1": before.get("extension_attribute1", ""),
        "extension_attribute3": before.get("extension_attribute3", ""),
        "given_name": before.get("given_name", ""),
        "surname": before.get("surname", ""),
        "display_name": before.get("display_name", ""),
        "sam_account_name": new.get("sam_account_name", before.get("sam_account_name", "")),
        "mail": new.get("mail", before.get("mail", "")),
        "user_principal_name": new.get("user_principal_name", before.get("user_principal_name", "")),
        "previous_mail": before.get("mail", ""),
        "previous_sam_account_name": before.get("sam_account_name", ""),
        "noticed_in_job": reservation.get("notice_job_id", ""),
        "plan": plan,
        "eligibility": planned["eligibility"],
    }


class StudentPilotMigrationService(ConfigBackedService):
    """Migrate legacy student accounts to the pilot identity scheme."""

    def _store(self) -> PilotReservationStore:
        return PilotReservationStore(self.audit.audit_dir)

    def _apply(self, client: Any, user_dn: str, row: dict[str, Any], *, dry_run: bool) -> None:
        plan = row["plan"]
        if dry_run:
            row["status"] = STATUS_DRY_MIGRATE
            promised = " (the address in the notice already sent)" if row.get("noticed_in_job") else ""
            row["messages"] = [
                f"Would migrate identity to {plan['new']['user_principal_name']}{promised} "
                f"and keep {len(plan['legacy_aliases'])} legacy alias(es)"
            ]
            row["details"] = row["messages"][0]
            return
        ldap_changes = {
            "userPrincipalName": plan["new"]["user_principal_name"],
            "mail": plan["new"]["mail"],
            "sAMAccountName": plan["new"]["sam_account_name"],
        }
        steps: list[dict[str, Any]] = []
        try:
            client.update_user_attributes(user_dn, ldap_changes)
            steps.append({"step": "update_attributes", "status": "OK", "changes": ldap_changes})
            client.set_proxy_addresses(user_dn, plan["proxy_addresses_after"])
            steps.append({"step": "set_proxy_addresses", "status": "OK", "after": plan["proxy_addresses_after"]})
            row["status"] = STATUS_MIGRATED
            row["messages"] = [
                f"Identity migrated to {plan['new']['user_principal_name']}; "
                f"legacy address kept as secondary alias"
            ]
        except Exception as exc:
            row["status"] = STATUS_FAILED
            row["messages"] = [str(exc)]
        row["details"] = row["messages"][0]
        row["steps"] = steps
        if row["status"] == STATUS_MIGRATED:
            try:
                self._store().release(user_dn, row.get("extension_attribute3", ""))
            except Exception:  # the migration happened; a stale promise is harmless
                pass

    def _finish(self, job: ImportJob, *, dry_run: bool, run_adsync: bool) -> ImportJob:
        adsync_result = None
        migrated = any(row.get("status") == STATUS_MIGRATED for row in job.rows)
        if run_adsync and not dry_run and migrated:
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

    def migrate(self, user_dn: str, *, dry_run: bool = True, run_adsync: bool = False) -> ImportJob:
        self.reload_config()
        store = self._store()
        with self._ad_client() as client:
            planned = plan_account_migration(
                client, user_dn, self.config, store=store, reservations=store.load(), claimed=set()
            )
            if planned["status"] == STATUS_NOT_ELIGIBLE:
                raise ValueError("Account is not eligible for pilot migration: " + planned["reason"])
            if planned["status"] == STATUS_CONFLICT:
                raise ValueError(planned["reason"])
            job = self.audit.create_job(
                dry_run=dry_run, source_files=[], run_type="user_pilot_migration", target_ou=""
            )
            row = _migration_row(user_dn, planned)
            self._apply(client, user_dn, row, dry_run=dry_run)
            self.audit.append_event(job, row)
        return self._finish(job, dry_run=dry_run, run_adsync=run_adsync)

    def migrate_batch(
        self,
        user_dns: list[str],
        *,
        dry_run: bool = True,
        run_adsync: bool = False,
        require_notice: bool = False,
    ) -> ImportJob:
        """Migrate a directory selection as one reviewable job.

        Every account is planned before any is written, in the same pass the
        dry run uses, so the live run assigns what the dry run showed — and,
        for a notified student, what the notice promised. One account that
        cannot move is a row in the report, never the end of the batch.

        `require_notice` skips accounts that were never sent the advance
        notice, so nobody's sign-in changes without warning.
        """
        self.reload_config()
        cfg = pilot_settings(self.config)
        targets: list[str] = []
        seen: set[str] = set()
        for dn in user_dns:
            dn = str(dn or "").strip()
            if dn and dn.casefold() not in seen:
                seen.add(dn.casefold())
                targets.append(dn)
        if not targets:
            raise ValueError("Select at least one account.")
        if cfg["bulk_max"] and len(targets) > cfg["bulk_max"]:
            raise ValueError(
                f"{len(targets)} accounts selected but the batch cap is {cfg['bulk_max']} "
                "(student_identity_pilot.migration_bulk_max). Narrow the selection and run it in slices."
            )
        if not cfg["migration_enabled"]:
            raise ValueError("Pilot migration is disabled (student_identity_pilot.migration_enabled)")

        store = self._store()
        reservations = store.load()
        claimed: set[str] = set()
        job = self.audit.create_job(
            dry_run=dry_run, source_files=[], run_type="user_pilot_migration", target_ou=""
        )
        with self._ad_client() as client:
            for user_dn in targets:
                try:
                    planned = plan_account_migration(
                        client, user_dn, self.config, store=store,
                        reservations=reservations, claimed=claimed,
                    )
                except Exception as exc:
                    self.audit.append_event(job, {
                        "action": "MIGRATE_STUDENT_PILOT",
                        "distinguished_name": user_dn,
                        "status": STATUS_FAILED,
                        "details": str(exc),
                        "messages": [str(exc)],
                    })
                    continue
                row = _migration_row(user_dn, planned)
                if planned["status"]:
                    row["status"] = planned["status"]
                    row["details"] = planned["reason"]
                    row["messages"] = [planned["reason"]]
                elif require_notice and not planned["reservation"]:
                    row["status"] = STATUS_NOT_NOTIFIED
                    row["details"] = (
                        "Skipped — no migration notice has been sent to this student. "
                        "Send the notice first, or untick 'Only notified accounts'."
                    )
                    row["messages"] = [row["details"]]
                else:
                    self._apply(client, user_dn, row, dry_run=dry_run)
                self.audit.append_event(job, row)
        return self._finish(job, dry_run=dry_run, run_adsync=run_adsync)
