"""Student identity pilot migration — legacy @mvsu.edu -> @students.mvsu.edu.

Phase 4 of docs/FUTURE-STUDENTS-DOMAIN-PILOT.md: migrate an existing legacy
student account to the pilot identity scheme (``jsmith1@students.mvsu.edu``)
while keeping the old @mvsu.edu address as a secondary smtp alias so mail to
the old address still delivers. Sign-in is always the new assigned UPN.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from app.audit.logger import ImportJob
from app.audit.pilot_reservations import PilotReservationStore
from app.documents.student_sso import StudentSsoDocumentService
from app.transform.exo_script import plan_cloud_alias_fix
from app.transform.names import primary_first_name, primary_last_name, sanitize_account_part
from app.transform.pilot_license_guard import assess_licenses, compare_licenses, pilot_domain_problem
from app.transform.student_pilot_migration import build_migration_plan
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
#: Held back because the student's license would not survive the rename.
STATUS_LICENSE_AT_RISK = "LICENSE_AT_RISK"

#: After-the-fact checks on a migrated account, read from Entra.
VERIFY_OK = "VERIFIED"
VERIFY_NOT_SYNCED = "NOT_SYNCED_YET"
VERIFY_LICENSE_MISSING = "LICENSE_MISSING"
VERIFY_NO_CLOUD = "NO_CLOUD_ACCOUNT"
VERIFY_ERROR = "VERIFY_FAILED"

#: Whether the migrated mailbox carries an onmicrosoft alias for its new name.
#: Exchange Online made the old one from the pre-migration alias and does not
#: regenerate it, so a migrated student is missing the new one until it is added.
ALIAS_OK = "OK"
ALIAS_MISSING = "MISSING"
ALIAS_ADDED = "ADDED"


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
        # Any object answering to the address — mail, UPN or an smtp: alias,
        # on a user, contact or group — makes it taken; a primary-mail lookup
        # alone missed the aliases rename and migration deliberately keep.
        holders = client.find_address_holders(f"{local}@{cfg['domain']}")
        if any(dn.casefold() != user_dn.casefold() for dn in holders):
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
        "display_name": new.get("display_name") or before.get("display_name", ""),
        "sam_account_name": new.get("sam_account_name", before.get("sam_account_name", "")),
        "mail": new.get("mail", before.get("mail", "")),
        "user_principal_name": new.get("user_principal_name", before.get("user_principal_name", "")),
        "previous_mail": before.get("mail", ""),
        "previous_sam_account_name": before.get("sam_account_name", ""),
        "noticed_in_job": reservation.get("notice_job_id", ""),
        "plan": plan,
        "eligibility": planned["eligibility"],
    }


# ---------------------------------------------------------------------------
# Banner, after Verify
# ---------------------------------------------------------------------------
#
# A migrated student's new address exists in AD the moment the migration
# returns, but mail to it is only delivered once AD Connect has carried the new
# aliases to Exchange Online. Banner sends to whatever GOREMAL holds, so posting
# before then risks bounces — while the old @mvsu.edu address keeps working
# throughout (it is kept as an alias), so posting late costs nothing. Hence:
# only rows Verify has read as VERIFIED are offered to Banner, each row records
# what Banner answered, and the report counts what is still waiting.

#: Banner answers that mean GOREMAL now holds the new address.
BANNER_DONE = frozenset({"UPDATED", "NO_CHANGE"})


def migration_banner_candidates(job: ImportJob) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """(rows to post, what was held back and why) for a live migration job."""
    candidates: list[dict[str, str]] = []
    not_verified = already_posted = 0
    for row in job.rows:
        if row.get("status") != STATUS_MIGRATED:
            continue
        if str(row.get("banner_status") or "") in BANNER_DONE:
            already_posted += 1
            continue
        if row.get("verify_status") != VERIFY_OK:
            not_verified += 1
            continue
        student_id = str(row.get("extension_attribute3") or row.get("student_id") or "").strip()
        address = str(row.get("mail") or "").strip()
        if student_id and address:
            candidates.append({"student_id": student_id, "email_address": address})
    held: dict[str, Any] = {"not_verified": not_verified, "already_posted": already_posted}
    if not_verified:
        held["message"] = (
            f"{not_verified} migrated student(s) are not offered yet: Verify in Entra has not "
            "read them as VERIFIED, so their new mailbox may not receive mail. Verify again "
            "after AD Connect has synced."
        )
    return candidates, held


def stamp_banner_results(job: ImportJob, banner_job: ImportJob) -> int:
    """Record each Banner answer on the migration row it was for; returns rows stamped."""
    by_id = {
        str(row.get("student_id") or "").strip().upper(): row
        for row in banner_job.rows
        if row.get("student_id")
    }
    stamped = 0
    for row in job.rows:
        if row.get("status") != STATUS_MIGRATED:
            continue
        key = str(row.get("extension_attribute3") or row.get("student_id") or "").strip().upper()
        answer = by_id.get(key)
        if answer is None:
            continue
        row["banner_status"] = str(answer.get("status") or "")
        row["banner_job_id"] = banner_job.job_id
        if answer.get("message"):
            row["banner_details"] = str(answer["message"])
        stamped += 1
    refresh_banner_summary(job)
    return stamped


def refresh_banner_summary(job: ImportJob) -> None:
    migrated = [row for row in job.rows if row.get("status") == STATUS_MIGRATED]
    posted = sum(1 for row in migrated if str(row.get("banner_status") or "") in BANNER_DONE)
    for key in ("BANNER_POSTED", "BANNER_PENDING"):
        job.summary.pop(key, None)
    if posted:
        job.summary["BANNER_POSTED"] = posted
    if len(migrated) - posted:
        # Migrated but GOREMAL still holds the old address: the batch that
        # slipped through is visible on the report rather than found later.
        job.summary["BANNER_PENDING"] = len(migrated) - posted


def refresh_alias_summary(job: ImportJob) -> None:
    """ALIAS_MISSING / ALIAS_ADDED on the summary, from the rows' alias_status."""
    for key in ("ALIAS_MISSING", "ALIAS_ADDED"):
        job.summary.pop(key, None)
    for status in (ALIAS_MISSING, ALIAS_ADDED):
        count = sum(
            1 for row in job.rows if row.get("status") == STATUS_MIGRATED and row.get("alias_status") == status
        )
        if count:
            job.summary[f"ALIAS_{status}"] = count


class CloudLicenseCheck:
    """The Entra reads a migration run makes once, and the per-account check.

    Once per run: whether the pilot domain can carry sign-ins, every group's
    membership rule, and the tenant's SKU names. Per account: where each of the
    student's licenses comes from (`pilot_license_guard.assess_licenses`).
    """

    def __init__(self, graph: Any, pilot_domain: str) -> None:
        self.graph = graph
        self.domain_problem = pilot_domain_problem(graph.get_domain(pilot_domain), pilot_domain)
        self.groups = {str(g.get("id") or "").lower(): g for g in graph.iter_dynamic_groups()}
        self.sku_names = {
            str(s.get("skuId") or "").lower(): str(s.get("skuPartNumber") or s.get("skuId") or "")
            for s in graph.list_subscribed_skus()
        }

    def account(self, before: dict[str, Any]) -> dict[str, Any]:
        user = self.graph.get_user_by_identity(
            upn=str(before.get("user_principal_name") or ""), mail=str(before.get("mail") or "")
        )
        if not user or not user.get("id"):
            return {
                "cloud_id": "",
                "licenses": [],
                "at_risk": [],
                "note": "no Entra account found for this student, so there is no license to keep",
            }
        states = self.graph.get_license_assignment_states(user["id"])
        return {"cloud_id": str(user["id"]), **assess_licenses(states, self.groups, self.sku_names), "note": ""}


def describe_licenses(licenses: list[dict[str, Any]]) -> str:
    if not licenses:
        return "none"
    return "; ".join(f"{item['sku']} ({item['source']})" for item in licenses)


class StudentPilotMigrationService(ConfigBackedService):
    """Migrate legacy student accounts to the pilot identity scheme."""

    def _cloud_check(self, cfg: dict[str, Any]) -> CloudLicenseCheck:
        graph = self._graph_client(required=False)
        if graph is None:
            raise ValueError(
                "Pilot migration checks each student's M365 license in Entra before changing their "
                "sign-in, and Microsoft Graph is not configured (AZURE_* in .env)."
            )
        return CloudLicenseCheck(graph, cfg["domain"])

    def _license_gate(self, check: CloudLicenseCheck, planned: dict[str, Any], row: dict[str, Any]) -> bool:
        """Snapshot the student's licenses onto the row; False when the migration must not run.

        A license the rename would drop holds the row back. So does not being
        able to read them — "could not check" must not read as "safe".
        """
        try:
            cloud = check.account(planned["before"])
        except Exception as exc:
            row["status"] = STATUS_LICENSE_AT_RISK
            row["details"] = f"Not migrated — could not read this student's licenses in Entra: {exc}"
            row["messages"] = [row["details"]]
            return False
        row["cloud_id"] = cloud["cloud_id"]
        row["licenses_before"] = cloud["licenses"]
        row["license_summary"] = describe_licenses(cloud["licenses"])
        if cloud["at_risk"]:
            reasons = "; ".join(item["reason"] for item in cloud["at_risk"])
            row["status"] = STATUS_LICENSE_AT_RISK
            row["details"] = (
                f"Not migrated — {reasons}. Change that group's rule to key on something the "
                "migration does not touch (extensionAttribute1 or extensionAttribute4), then run again."
            )
            row["messages"] = [row["details"]]
            return False
        if cloud["note"]:
            row["license_note"] = cloud["note"]
        return True

    def _store(self) -> PilotReservationStore:
        return PilotReservationStore(self.audit.audit_dir)

    def _apply(self, client: Any, user_dn: str, row: dict[str, Any], *, dry_run: bool) -> None:
        plan = row["plan"]
        if dry_run:
            row["status"] = STATUS_DRY_MIGRATE
            promised = " (the address in the notice already sent)" if row.get("noticed_in_job") else ""
            row["messages"] = [
                f"Would migrate identity to {plan['new']['user_principal_name']}{promised} "
                f"and keep {len(plan['legacy_aliases'])} legacy alias(es); "
                f"licenses kept: {row.get('license_summary') or 'not checked'}"
                + (
                    f"; would set the empty display name to '{plan['new']['display_name']}'"
                    if plan.get("display_name_filled")
                    else ""
                )
            ]
            row["details"] = row["messages"][0]
            return
        # One modify for the whole identity. As two (attributes, then
        # proxies), a failure between them left the new UPN and mail beside the
        # old primary SMTP — an account Exchange and AD Connect disagree about.
        ldap_changes = {
            "userPrincipalName": plan["new"]["user_principal_name"],
            "mail": plan["new"]["mail"],
            "sAMAccountName": plan["new"]["sam_account_name"],
            "proxyAddresses": list(plan["proxy_addresses_after"]),
        }
        if plan.get("display_name_filled"):
            ldap_changes["displayName"] = plan["new"]["display_name"]
        steps: list[dict[str, Any]] = []
        try:
            client.update_user_attributes(user_dn, ldap_changes)
            steps.append({"step": "update_identity", "status": "OK", "changes": ldap_changes})
            row["status"] = STATUS_MIGRATED
            row["messages"] = [
                f"Identity migrated to {plan['new']['user_principal_name']}; "
                f"legacy address kept as secondary alias"
                + (
                    f"; display name set to '{plan['new']['display_name']}' (was empty)"
                    if plan.get("display_name_filled")
                    else ""
                )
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
        cfg = pilot_settings(self.config)
        check = self._cloud_check(cfg)
        if check.domain_problem and not dry_run:
            raise ValueError(check.domain_problem)
        store = self._store()
        with self._ad_client() as client:
            planned = plan_account_migration(
                client, user_dn, self.config, store=store, reservations=store.load(), claimed=set()
            )
            if planned["status"] == STATUS_NOT_ELIGIBLE:
                raise ValueError("Account is not eligible for pilot migration: " + planned["reason"])
            if planned["status"] == STATUS_CONFLICT:
                raise ValueError(planned["reason"])
            row = _migration_row(user_dn, planned)
            if not self._license_gate(check, planned, row):
                raise ValueError(row["details"])
            job = self.audit.create_job(
                dry_run=dry_run, source_files=[], run_type="user_pilot_migration", target_ou=""
            )
            self._note_domain(job, check)
            self._apply(client, user_dn, row, dry_run=dry_run)
            self.audit.append_event(job, row)
        return self._finish(job, dry_run=dry_run, run_adsync=run_adsync)

    def _note_domain(self, job: ImportJob, check: CloudLicenseCheck) -> None:
        if check.domain_problem:
            self.audit.append_issue(job, {"code": "PILOT_DOMAIN_NOT_READY", "message": check.domain_problem})

    def verify_job(self, job_id: str) -> ImportJob:
        """Check every migrated account of a live migration job in Entra.

        A migration is done in AD the moment the modify returns; it is done for
        the student when AD Connect has carried the new UPN to Entra and their
        license is still there. This reads both, per account, against the
        license snapshot taken at migration time, and records the answer on the
        row — so "did anyone lose a license?" is a filter on the report, run
        again until nothing says NOT_SYNCED_YET.
        """
        self.reload_config()
        job = self.audit.load_job(job_id)
        if job is None:
            raise LookupError("Job not found")
        if job.run_type != "user_pilot_migration" or job.dry_run:
            raise ValueError("Verify reads a live pilot migration job; this is not one.")
        graph = self._graph_client(required=False)
        if graph is None:
            raise ValueError("Verifying a migration reads Entra, and Microsoft Graph is not configured.")
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        counts: dict[str, int] = {}
        for row in job.rows:
            if row.get("status") != STATUS_MIGRATED:
                continue
            status, details, cloud_user = self._verify_row(graph, row)
            row["verify_status"] = status
            row["verify_details"] = details
            row["verified_at"] = checked_at
            counts[status] = counts.get(status, 0) + 1
            self._check_cloud_alias(row, cloud_user if status != VERIFY_NOT_SYNCED else None)
        for key in [k for k in job.summary if k.startswith("VERIFY_")]:
            job.summary.pop(key, None)
        for status, count in counts.items():
            job.summary[f"VERIFY_{status}"] = count
        refresh_alias_summary(job)
        refresh_banner_summary(job)
        job.banner = self._post_verified_to_banner(job)
        self.audit.save_job(job)
        return job

    def _post_verified_to_banner(self, job: ImportJob) -> dict[str, Any] | None:
        """With student_identity_pilot.banner_post_after_verify on, post what Verify just cleared.

        Off by default, like banner.auto_post_after_import: Banner is the system
        of record and an install turns this on deliberately. It never posts a
        row Verify has not read as VERIFIED, and it is subject to the same
        permissions as posting by hand — user.update and write.execute.
        """
        if not (self.config.get("student_identity_pilot") or {}).get("banner_post_after_verify"):
            return None
        from app.security.identity import current_operator
        from app.security.permissions import USER_UPDATE, WRITE_EXECUTE
        from app.services.banner_email_service import BannerEmailService

        operator = current_operator()
        if operator is not None and not (operator.has(USER_UPDATE) and operator.has(WRITE_EXECUTE)):
            return {"status": "skipped", "reason": "Posting to Banner needs user.update and write.execute."}
        candidates, held = migration_banner_candidates(job)
        if not candidates:
            return {"status": "skipped", "reason": "No newly verified students to post.", **held}
        service = BannerEmailService()
        if service.backend() == "unconfigured":
            return {"status": "skipped", "reason": "Banner is not configured on this install."}
        try:
            banner_job = service.update_student_emails(candidates, dry_run=False)
        except Exception as exc:  # noqa: BLE001 - verification already succeeded
            return {"status": "failed", "message": str(exc), "requested": len(candidates)}
        stamped = stamp_banner_results(job, banner_job)
        return {
            "status": "completed",
            "job_id": banner_job.job_id,
            "requested": len(candidates),
            "posted": sum(1 for r in banner_job.rows if r.get("status") in BANNER_DONE),
            "failed": sum(1 for r in banner_job.rows if r.get("status") == "FAILED"),
            "stamped": stamped,
            **held,
        }

    def _onmicrosoft_domain(self) -> str:
        editor_cfg = self.config.get("user_editor", {}) or {}
        return str(editor_cfg.get("onmicrosoft_domain") or "mvsu.onmicrosoft.com")

    def _check_cloud_alias(self, row: dict[str, Any], cloud_user: dict[str, Any] | None) -> None:
        """Record whether the mailbox has an onmicrosoft alias for the new name.

        Only once Entra shows the new sign-in: before that the old alias is
        still the right one. A user with no proxy addresses has no mailbox to
        add one to, and is left unchecked rather than reported missing. The
        pre-migration alias is kept (`is_pilot_legacy_cloud_alias`), so the
        only change this can call for is an addition.
        """
        if not cloud_user or "proxyAddresses" not in cloud_user:
            return
        proxies = [str(item) for item in cloud_user.get("proxyAddresses") or [] if item]
        if not proxies:
            row.pop("alias_status", None)
            row.pop("alias_add", None)
            return
        upn = str(row.get("user_principal_name") or "").strip()
        plan = plan_cloud_alias_fix(
            proxies,
            mail=str(row.get("mail") or upn),
            upn=upn,
            onmicrosoft_domain=self._onmicrosoft_domain(),
        )
        if cloud_user.get("id") and not row.get("cloud_id"):
            row["cloud_id"] = cloud_user["id"]
        if plan.add:
            row["alias_status"] = ALIAS_MISSING
            row["alias_add"] = plan.add[0].partition(":")[2]
        else:
            row["alias_status"] = ALIAS_OK
            row.pop("alias_add", None)

    def fix_cloud_aliases(self, job_id: str, *, dry_run: bool = True) -> tuple[ImportJob, dict[str, Any]]:
        """Add the missing onmicrosoft alias to every migrated mailbox Verify flagged.

        Add-only: the plan is built here from what Verify recorded, never taken
        from the browser, and it removes nothing — the old alias stays. Runs
        through the cloud alias batch fix (same EXO script, precheck and cap),
        one `cloud_alias_batch_fix` job per `ad_audit.cloud_alias.batch_max`
        mailboxes, and stamps the result back on the migration report.
        """
        from app.services.cloud_alias_service import CloudAliasService

        self.reload_config()
        job = self.audit.load_job(job_id)
        if job is None:
            raise LookupError("Job not found")
        if job.run_type != "user_pilot_migration" or job.dry_run:
            raise ValueError("The alias fix reads a live pilot migration job; this is not one.")
        targets = [
            row
            for row in job.rows
            if row.get("status") == STATUS_MIGRATED
            and row.get("alias_status") == ALIAS_MISSING
            and row.get("alias_add")
            and row.get("user_principal_name")
        ]
        if not targets:
            raise ValueError(
                "No migrated mailbox is recorded as missing its new onmicrosoft alias. "
                "Run Verify in Entra first — it is what finds them."
            )
        findings = []
        for row in targets:
            upn = str(row["user_principal_name"])
            address = f"smtp:{row['alias_add']}"
            findings.append(
                {
                    "category": "MISSING_ONMICROSOFT",
                    "status": "MISSING_ONMICROSOFT",
                    "display_name": row.get("display_name") or "",
                    "mail": row.get("mail") or upn,
                    "user_principal_name": upn,
                    "cloud_id": row.get("cloud_id") or "",
                    "extension_attribute3": row.get("extension_attribute3") or "",
                    "stale_alias": "",
                    "correct_alias": address,
                    "plan": {"identity": upn, "add": [address], "remove": [], "has_changes": True},
                    "actionable": True,
                    "migration_job_id": job.job_id,
                    "details": f"Add {row['alias_add']} beside the pre-migration alias",
                }
            )
        service = CloudAliasService()
        batch_max = max(1, int(service.cloud_cfg.get("batch_max", 50)))
        alias_jobs: list[ImportJob] = []
        for start in range(0, len(findings), batch_max):
            alias_jobs.append(service.remediate(findings[start : start + batch_max], dry_run=dry_run))

        outcome: dict[str, int] = {}
        by_upn = {str(row["user_principal_name"]).casefold(): row for row in targets}
        for alias_job in alias_jobs:
            for alias_row in alias_job.rows:
                status = str(alias_row.get("status") or "")
                outcome[status] = outcome.get(status, 0) + 1
                if dry_run:
                    continue
                row = by_upn.get(str(alias_row.get("user_principal_name") or "").casefold())
                if row is None:
                    continue
                row["alias_fix_job_id"] = alias_job.job_id
                if status == "FIXED":
                    row["alias_status"] = ALIAS_ADDED
                elif status == "EXO_OK_SKIPPED":
                    # Exchange already had it; Entra had not caught up yet.
                    row["alias_status"] = ALIAS_OK
                    row.pop("alias_add", None)
        if not dry_run:
            refresh_alias_summary(job)
            self.audit.save_job(job)
        return job, {
            "dry_run": dry_run,
            "requested": len(findings),
            "job_ids": [item.job_id for item in alias_jobs],
            "outcome": outcome,
        }

    @staticmethod
    def _verify_row(graph: Any, row: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        new_upn = str(row.get("user_principal_name") or "").lower()
        user: dict[str, Any] | None = None
        try:
            user = graph.get_user_by_id(row["cloud_id"]) if row.get("cloud_id") else None
            if user is None:
                user = graph.get_user_by_identity(upn=new_upn, mail=str(row.get("previous_mail") or ""))
            if not user or not user.get("id"):
                if not row.get("licenses_before"):
                    return VERIFY_NO_CLOUD, "No Entra account found, and none was found before the migration either", None
                return VERIFY_NO_CLOUD, "The Entra account seen before the migration can no longer be found", None
            if str(user.get("userPrincipalName") or "").lower() != new_upn:
                return (
                    VERIFY_NOT_SYNCED,
                    f"Entra still shows {user.get('userPrincipalName')}; AD Connect has not carried the "
                    "new sign-in yet. Run a sync or wait for the next cycle, then verify again.",
                    user,
                )
            held = {
                str(state.get("skuId") or "").lower()
                for state in graph.get_license_assignment_states(user["id"])
                if str(state.get("state") or "Active").lower() in {"active", "activewithwarning"}
            }
        except Exception as exc:
            return VERIFY_ERROR, f"Could not read this account in Entra: {exc}", user
        missing = compare_licenses(row.get("licenses_before") or [], held)
        if missing:
            names = ", ".join(f"{item['sku']} (was {item['source']})" for item in missing)
            return (
                VERIFY_LICENSE_MISSING,
                f"Signs in as {new_upn} but no longer holds {names}. Re-license from the Licensing "
                "workspace, and check that group's rule before migrating more students.",
                user,
            )
        kept = ", ".join(item["sku"] for item in row.get("licenses_before") or []) or "none to keep"
        return VERIFY_OK, f"Signs in as {new_upn}; licenses kept: {kept}", user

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
        check = self._cloud_check(cfg)
        # A rehearsal still runs, with the problem on the report, so the rest
        # of the plan can be checked while the domain is being set up.
        if check.domain_problem and not dry_run:
            raise ValueError(check.domain_problem)

        store = self._store()
        reservations = store.load()
        claimed: set[str] = set()
        job = self.audit.create_job(
            dry_run=dry_run, source_files=[], run_type="user_pilot_migration", target_ou=""
        )
        self._note_domain(job, check)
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
                # The licence check first, for every account it can plan: it only
                # reads, and a rehearsal is how the licence question gets
                # answered — before students are emailed a new address, not
                # after. A student never sent the notice is still skipped,
                # with their licences reported alongside.
                elif not self._license_gate(check, planned, row):
                    pass
                elif require_notice and not planned["reservation"]:
                    row["status"] = STATUS_NOT_NOTIFIED
                    row["details"] = (
                        "Skipped — no migration notice has been sent to this student. "
                        "Send the notice first, or untick 'Only notified accounts'. "
                        f"Licenses checked: {row.get('license_summary') or 'none'} — kept by the migration."
                    )
                    row["messages"] = [row["details"]]
                else:
                    self._apply(client, user_dn, row, dry_run=dry_run)
                self.audit.append_event(job, row)
        return self._finish(job, dry_run=dry_run, run_adsync=run_adsync)
