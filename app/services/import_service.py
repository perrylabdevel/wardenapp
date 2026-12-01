from __future__ import annotations

import json
import time
from collections import defaultdict
from typing import Any

from app.ad.client import ADClient, excluded_ous_from_config
from app.services.remediation_service import account_delete_enabled
from app.services.snapshot_service import SnapshotService
from app.ad.sync import SyncExecution, SyncPolicyType, current_host, get_adsync_status, trigger_adsync
from app.audit.logger import ImportJob
from app.azure.licensing import assign_license_for_user, license_label_for_user_type
from app.config_store import apply_editable_updates, get_editable_settings, save_yaml_config
from app.documents.student_sso import StudentSsoDocumentService
from app.preferences.store import for_current_operator
from app.notifications.service import AccountNotificationService
from app.services.sso_dispatch_service import dispatch_status as sso_dispatch_status
from app.services.pilot_notice_service import notice_status as pilot_notice_status
from app.transform.source_parser import SourceRow, dedupe_rows, summarize_batch_formats
from app.transform.names import build_password, truncate_for_suffix
from app.transform.planner import PlannedUser, RowStatus, SuffixStrategy, _sam_suffixes
from app.transform.reconcile import (
    RowAction,
    _account_on_domain,
    _extension_attrs_for_create,
    _is_staff_account,
    plan_user_reconcile,
)
from app.transform.student_pilot import StudentPilotConfig
from app.audit.pilot_reservations import PilotReservationStore
from app.transform.student_pilot_migration import build_migration_plan
from app.services.base import ConfigBackedService


class MixedBatchError(ValueError):
    """Strict batch mode rejected an upload mixing student and staff CSV formats."""

    def __init__(self, formats: dict[str, list[str]]) -> None:
        self.formats = formats
        breakdown = "; ".join(
            f"{fmt}: {', '.join(files)}" for fmt, files in sorted(formats.items())
        )
        super().__init__(
            "Mixed student/staff CSV formats in one batch "
            f"({breakdown}). Remove files or enable mixed batch in Settings "
            "(import.allow_mixed_batch)."
        )


def _summarize_license_failures(
    results: list[dict[str, Any]], summary: dict[str, int]
) -> str:
    """One line naming why licenses did not land, for the screen driving the run."""
    assigned = summary.get("ASSIGNED", 0) + summary.get("ALREADY_ASSIGNED", 0)
    failed = summary.get("FAILED", 0)
    if not failed:
        return f"{assigned} account(s) licensed"

    reasons: list[str] = []
    for result in results:
        if result.get("status") == "FAILED":
            reason = str(result.get("message") or "").strip() or "no reason reported"
            if reason not in reasons:
                reasons.append(reason)
    head = (
        f"{failed} account(s) not licensed"
        if not assigned
        else f"{assigned} licensed, {failed} not licensed"
    )
    shown = "; ".join(reasons[:3])
    if len(reasons) > 3:
        shown += f"; and {len(reasons) - 3} more reason(s)"
    return f"{head} — {shown}"


def resolve_row_user_type(row: SourceRow, *, batch_mode: str, default_user_type: str) -> str:
    """Mixed mode routes each row by its source file's detected CSV format."""
    if batch_mode == "mixed":
        return row.csv_format
    return default_user_type


class ImportService(ConfigBackedService):
    def get_config_summary(self) -> dict[str, Any]:
        ad_cfg = self.config.get("ad", {})
        audit_cfg = self.config.get("ad_audit", {})
        adsync = self.config.get("adsync", {})
        licensing = self.config.get("licensing", {})
        base_dn = (ad_cfg.get("base_dn") or "").strip()
        return {
            "domains": self.config.get("domains", {}),
            "ous": self.config.get("ous", {}),
            "defaults": self.config.get("defaults", {}),
            "sam_account": self.config.get("sam_account", {}),
            "import": {
                "account_enabled": self.config.get("import", {}).get("account_enabled", True),
                "force_password_change": self.config.get("import", {}).get("force_password_change", False),
                "ms_np_allow_dialin": self.config.get("import", {}).get("ms_np_allow_dialin", True),
                # Per-operator where a preference exists, so the console shows
                # this person what their next run will actually do rather than
                # what the install would do for somebody else.
                "allow_mixed_batch": bool(for_current_operator("import.allow_mixed_batch", self.config)),
                "default_batch_mode": for_current_operator("import.default_batch_mode", self.config) or "strict",
                "exclude_ous": excluded_ous_from_config(self.config),
            },
            "snapshot": (
                snapshot.status() if (snapshot := SnapshotService().current()) else None
            ),
            "remediation": {
                # Drives whether the duplicate picker offers Delete at all. The
                # API enforces this too — the UI just does not dangle a button
                # that would be refused.
                "allow_account_delete": account_delete_enabled(self.config),
            },
            "ad": {
                "base_dn": base_dn,
            },
            "adsync": {
                "enabled": adsync.get("enabled", False),
                "host": adsync.get("host", ""),
                "execution": adsync.get("execution", "local"),
                "winrm_host": adsync.get("winrm_host", ""),
                "current_host": current_host(),
                "default_policy": adsync.get("default_policy", "delta"),
                "auto_sync_after_import": bool(
                    for_current_operator("adsync.auto_sync_after_import", self.config)
                ),
                "default_policy_effective": for_current_operator(
                    "adsync.default_policy", self.config
                ) or "delta",
            },
            "ad_audit": {
                "search_base": (audit_cfg.get("search_base") or base_dn).strip(),
                "stale_days": self.config.get("ad_audit", {}).get("stale_days", 365),
                "exclude_machine_accounts": self.config.get("ad_audit", {}).get("exclude_machine_accounts", True),
                "include_cloud_sign_in": self.config.get("ad_audit", {}).get("include_cloud_sign_in", True),
                "graph_configured": bool(
                    self.settings.azure_tenant_id
                    and self.settings.azure_client_id
                    and self.settings.azure_client_secret
                ),
                "disabled_ou": self.config.get("ad_audit", {}).get("disabled_ou", ""),
                "exclude_ous": self.config.get("ad_audit", {}).get("exclude_ous", []),
            },
            "name_lookup": {
                "enabled": self.config.get("name_lookup", {}).get("enabled", True),
                "max_lines": self.config.get("name_lookup", {}).get("max_lines", 200),
                "use_scan_cache": self.config.get("name_lookup", {}).get("use_scan_cache", True),
                "search_base": (
                    self.config.get("name_lookup", {}).get("search_base")
                    or audit_cfg.get("search_base")
                    or base_dn
                ).strip(),
            },
            "licensing": {
                "enabled": licensing.get("enabled", False),
                "usage_location_label": licensing.get("usage_location_label", "United States"),
                "student_sku": (licensing.get("student", {}) or {}).get("sku_name", "Office A1 Students"),
                "staff_sku": (licensing.get("staff", {}) or {}).get("sku_name", "Office A1 Faculty"),
                "graph_configured": bool(
                    self.settings.azure_tenant_id
                    and self.settings.azure_client_id
                    and self.settings.azure_client_secret
                ),
            },
            "notifications": {
                # Drives whether "Send SSO document" is offered as a live send.
                # The API enforces the same switch — the UI just says which gate
                # is in the way instead of hiding the button.
                "sso_document": sso_dispatch_status(self.config),
                "pilot_migration_notice": pilot_notice_status(self.config),
            },
            "confirmations": {
                # An install decision the browser needs in order to know whether
                # to skip the consent dialog for an admin. It is *only* about the
                # dialog: the API's typed-confirmation header, its permission
                # table and its dry-run gate are all untouched by it, so an
                # install that turns this on has removed a reading step, not a
                # control.
                "suppress_for_admins": bool(
                    (self.config.get("confirmations") or {}).get("suppress_for_admins", False)
                ),
            },
            "student_identity_pilot": StudentPilotConfig.from_config(self.config).__dict__,
        }

    def get_settings_form(self) -> dict[str, Any]:
        self.reload_config()
        return get_editable_settings(self.config)

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        self.reload_config()
        merged, changed = apply_editable_updates(self.config, updates)
        if changed:
            save_yaml_config(merged)
        self.reload_config()
        return {
            "changed": changed,
            "settings": get_editable_settings(self.config),
            "summary": self.get_config_summary(),
        }

    def _adsync_settings(self) -> dict[str, Any]:
        return self.config.get("adsync", {})

    def _adsync_kwargs(self, adsync: dict[str, Any]) -> dict[str, Any]:
        execution = SyncExecution(adsync.get("execution", "local"))
        return {
            "powershell_path": adsync.get("powershell_path", "powershell.exe"),
            "execution": execution,
            "expected_host": adsync.get("host", "MVSU-AZURE"),
            "winrm_host": adsync.get("winrm_host"),
            "require_local_host": adsync.get("require_local_host", execution == SyncExecution.LOCAL),
        }

    def _adsync_credentials(self) -> tuple[str, str]:
        # AD_SYNC_USER when set, bind account otherwise - see
        # ConfigBackedService._sync_host_credentials for why they are separable.
        return self._sync_host_credentials()

    def run_adsync(self, policy_type: SyncPolicyType | None = None) -> dict[str, Any]:
        self.reload_config()
        adsync = self._adsync_settings()
        if not adsync.get("enabled", False):
            raise ValueError("AD sync is disabled in config.yaml.")

        policy_name = (policy_type or SyncPolicyType(adsync.get("default_policy", "delta"))).value
        policy = SyncPolicyType(policy_name)
        bind_user, bind_password = self._adsync_credentials()

        return trigger_adsync(
            policy_type=policy,
            timeout_seconds=adsync.get("timeout_seconds", 300),
            bind_user=bind_user,
            bind_password=bind_password,
            adsync_config=adsync,
            **self._adsync_kwargs(adsync),
        )

    def get_adsync_status(self) -> dict[str, Any]:
        self.reload_config()
        adsync = self._adsync_settings()
        bind_user, bind_password = self._adsync_credentials()
        return get_adsync_status(
            timeout_seconds=min(adsync.get("timeout_seconds", 300), 60),
            bind_user=bind_user,
            bind_password=bind_password,
            adsync_config=adsync,
            **self._adsync_kwargs(adsync),
        )

    @staticmethod
    def parse_adsync_scheduler(status: dict[str, Any]) -> dict[str, Any]:
        raw = status.get("scheduler") or ""
        if isinstance(raw, dict):
            return raw
        try:
            return json.loads(str(raw))
        except (json.JSONDecodeError, TypeError):
            return {}

    @staticmethod
    def _parse_scheduler_bool(value: Any) -> bool:
        return str(value or "").strip().lower() in {"true", "1", "yes"}

    @staticmethod
    def scheduler_snapshot(status: dict[str, Any]) -> dict[str, str | bool]:
        sched = ImportService.parse_adsync_scheduler(status)
        last_success = str(sched.get("LastSuccessfulSyncCycleStartTime") or "").strip()
        if "0001" in last_success:
            last_success = ""
        return {
            "in_progress": ImportService._parse_scheduler_bool(sched.get("SyncCycleInProgress")),
            "next_sync_utc": str(sched.get("NextSyncCycleStartTimeInUTC") or "").strip(),
            "last_success": last_success,
        }

    @staticmethod
    def scheduler_progress_label(snap: dict[str, str | bool]) -> str:
        if snap.get("in_progress"):
            return "sync cycle in progress"
        if snap.get("next_sync_utc"):
            return f"next cycle {snap['next_sync_utc']}"
        if snap.get("last_success"):
            return f"last success {snap['last_success']}"
        return "unknown"

    @staticmethod
    def scheduler_success_time(status: dict[str, Any]) -> str:
        return str(ImportService.scheduler_snapshot(status).get("last_success") or "").strip()

    def wait_for_adsync_cycle_complete(
        self,
        *,
        baseline_success_time: str = "",
        baseline_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Poll Azure AD Connect until the active sync cycle finishes."""
        self.reload_config()
        adsync = self._adsync_settings()
        license_cfg = self._licensing_config()
        timeout = float(
            adsync.get("wait_for_completion_seconds")
            or license_cfg.get("after_sync_max_wait_seconds")
            or 600
        )
        poll = max(float(adsync.get("wait_poll_seconds", 10)), 5)
        base = baseline_snapshot or {}
        baseline_next = str(base.get("next_sync_utc") or "").strip()
        baseline_last = (baseline_success_time or str(base.get("last_success") or "")).strip()
        if "0001" in baseline_last:
            baseline_last = ""
        saw_in_progress = bool(base.get("in_progress"))
        started = time.monotonic()
        deadline = started + timeout
        last_label = "unknown"

        while time.monotonic() < deadline:
            snap = self.scheduler_snapshot(self.get_adsync_status())
            last_label = self.scheduler_progress_label(snap)

            if not baseline_next and snap["next_sync_utc"]:
                baseline_next = snap["next_sync_utc"]
            if not baseline_last and snap["last_success"]:
                baseline_last = snap["last_success"]
            if snap["in_progress"]:
                saw_in_progress = True

            if saw_in_progress and not snap["in_progress"]:
                return {
                    "status": "completed",
                    "message": "AD Connect sync cycle finished",
                    "last_successful_sync": snap["last_success"] or snap["next_sync_utc"],
                    "waited_seconds": round(time.monotonic() - started, 1),
                    "progress": last_label,
                }

            if (
                baseline_next
                and snap["next_sync_utc"]
                and snap["next_sync_utc"] != baseline_next
                and not snap["in_progress"]
            ):
                return {
                    "status": "completed",
                    "message": f"AD Connect sync cycle finished (next cycle {snap['next_sync_utc']})",
                    "last_successful_sync": snap["next_sync_utc"],
                    "waited_seconds": round(time.monotonic() - started, 1),
                    "progress": last_label,
                }

            if (
                baseline_last
                and snap["last_success"]
                and snap["last_success"] != baseline_last
            ):
                return {
                    "status": "completed",
                    "message": f"AD sync cycle completed at {snap['last_success']}",
                    "last_successful_sync": snap["last_success"],
                    "waited_seconds": round(time.monotonic() - started, 1),
                    "progress": last_label,
                }

            time.sleep(poll)

        return {
            "status": "timeout",
            "message": f"Timed out after {int(timeout)}s waiting for AD Connect sync ({last_label})",
            "last_successful_sync": baseline_last or baseline_next,
            "waited_seconds": round(time.monotonic() - started, 1),
            "progress": last_label,
        }

    def wait_for_created_users_in_entra(self, job: ImportJob) -> dict[str, Any]:
        """Poll Graph until every CREATED row from an import appears in Entra."""
        self.reload_config()
        license_cfg = self._licensing_config()
        created_rows = [row for row in job.rows if row.get("status") == "CREATED"]
        upns = [
            str(row.get("user_principal_name") or row.get("mail") or "").strip()
            for row in created_rows
        ]
        upns = [upn for upn in upns if upn]
        if not upns:
            return {"status": "skipped", "message": "No accounts to wait for", "pending": []}

        graph = self._graph_client(required=False)
        if graph is None:
            return {
                "status": "failed",
                "message": "Microsoft Graph is not configured — cannot verify Entra sync",
                "pending": upns,
            }

        timeout = float(license_cfg.get("cloud_user_timeout_seconds", 180))
        poll = max(float(license_cfg.get("cloud_user_poll_seconds", 15)), 5)
        started = time.monotonic()
        deadline = started + timeout
        pending = set(upns)
        found: list[str] = []

        while time.monotonic() < deadline and pending:
            for upn in list(pending):
                user = graph.get_user_by_identity(upn=upn)
                if user and user.get("id"):
                    pending.discard(upn)
                    found.append(upn)
            if not pending:
                break
            time.sleep(poll)

        waited = round(time.monotonic() - started, 1)
        if pending:
            return {
                "status": "timeout",
                "message": (
                    f"{len(pending)} account(s) not found in Entra after {int(timeout)}s — "
                    "AD sync may still be replicating"
                ),
                "pending": sorted(pending),
                "found": found,
                "waited_seconds": waited,
            }
        return {
            "status": "completed",
            "message": f"All {len(found)} account(s) visible in Entra",
            "pending": [],
            "found": found,
            "waited_seconds": waited,
        }

    def resolve_target_ou(self, user_type: str, override: str | None = None) -> str:
        target_ou = (override or "").strip() or self.config["ous"].get(user_type, "")
        if not target_ou:
            raise ValueError(
                f"Target OU for '{user_type}' is not configured. "
                f"Run AD discovery, set ous.{user_type} in config.yaml, or choose a target OU in the UI."
            )
        return target_ou

    def discover(self) -> dict[str, Any]:
        self.reload_config()
        with self._ad_client() as client:
            return client.discover()

    def test_connection(self) -> dict[str, Any]:
        self.reload_config()
        with self._ad_client() as client:
            return client.test_connection()

    def resolve_batch_mode(self, requested: str | None = None) -> str:
        """Effective batch mode for a preview run.

        An explicit mixed request requires import.allow_mixed_batch; a mixed
        config default without the flag silently falls back to strict (safe).
        """
        # Both resolved for the operator making the request, falling back to the
        # install value. `allow_mixed_batch` can only be narrowed by a preference
        # — an operator may refuse mixed batches for themselves, never permit
        # them where the install does not — so this cannot widen anything.
        allow_mixed = bool(for_current_operator("import.allow_mixed_batch", self.config))
        mode = (requested or "").strip().lower() or str(
            for_current_operator("import.default_batch_mode", self.config) or "strict"
        ).strip().lower()
        if mode not in {"strict", "mixed"}:
            raise ValueError("batch_mode must be 'strict' or 'mixed'")
        if mode == "mixed" and not allow_mixed:
            if requested:
                raise ValueError(
                    "Mixed batch mode is disabled. Enable 'Allow mixed student/staff "
                    "uploads' in Settings (import.allow_mixed_batch) first."
                )
            return "strict"
        return mode

    @staticmethod
    def build_batch_summary(rows: list[SourceRow], *, batch_mode: str = "strict") -> dict[str, Any]:
        formats = summarize_batch_formats(rows)
        return {
            "batch_mode": batch_mode,
            "student_files": len(formats.get("student", [])),
            "staff_files": len(formats.get("staff", [])),
            "student_rows": sum(1 for row in rows if row.csv_format == "student"),
            "staff_rows": sum(1 for row in rows if row.csv_format == "staff"),
            "mixed_batch": len(formats) > 1,
            "files": formats,
        }

    def preview_rows(
        self,
        rows: list[SourceRow],
        *,
        user_type: str = "student",
        suffix_strategy: SuffixStrategy = SuffixStrategy.NUMERIC,
        target_ou_override: str | None = None,
        batch_mode: str | None = None,
        student_identity_pilot: bool | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self.reload_config()
        unique_rows, dedupe_issues = dedupe_rows(rows)

        mode = self.resolve_batch_mode(batch_mode)
        formats = summarize_batch_formats(unique_rows)
        if mode != "mixed" and len(formats) > 1:
            raise MixedBatchError(formats)
        if mode == "mixed" and len(formats) > 1 and (target_ou_override or "").strip():
            raise ValueError(
                "A target OU override cannot be combined with a mixed-format batch — "
                "each row is routed to its configured student/staff OU."
            )

        sam_cfg = self.config["sam_account"]
        defaults = self.config.get("defaults") or {}
        usage_location = defaults.get("usage_location", "US")
        pilot_cfg = StudentPilotConfig.from_config(self.config)
        # A promised address must not be handed to someone else by an import.
        # An unreadable store raises: guessing "nothing promised" is how two
        # students end up told the same address.
        audit = getattr(self, "audit", None)
        if audit is not None:
            pilot_cfg.reserved_locals = PilotReservationStore(audit.audit_dir).held_locals()
        pilot_enabled = (
            bool(student_identity_pilot)
            if student_identity_pilot is not None
            else pilot_cfg.enabled
        )
        legacy_domain = str(self.config.get("domains", {}).get("student") or "mvsu.edu")

        # Per-user-type planning context (domain, OU, extensionAttribute1),
        # resolved lazily so single-format batches behave exactly as before.
        contexts: dict[str, dict[str, str]] = {}

        def _context(row_user_type: str) -> dict[str, str]:
            if row_user_type not in contexts:
                contexts[row_user_type] = {
                    "domain": self.config["domains"][row_user_type],
                    "target_ou": self.resolve_target_ou(row_user_type, target_ou_override),
                    "ext_attr": self.config["defaults"]["extension_attribute1"][row_user_type],
                    "ext_attr2": (defaults.get("extension_attribute2") or {}).get(row_user_type, ""),
                }
            return contexts[row_user_type]

        planned: list[dict[str, Any]] = []
        issues = [issue.__dict__ for issue in dedupe_issues]

        import_cfg = self.config["import"]
        ms_np_allow_dialin = import_cfg.get("ms_np_allow_dialin", True)

        name_groups: dict[tuple[str, str], list[SourceRow]] = defaultdict(list)
        for row in unique_rows:
            name_groups[(row.fname.strip().lower(), row.lname.strip().lower())].append(row)

        # What earlier rows of this batch are about to take. Each row is planned
        # against AD alone, so without this two John Smiths both plan
        # john.smith, the dry run shows both as creates, and the second fails
        # live. Pilot addresses go into the reservations the allocator already
        # skips, so the second student is simply given the next number.
        batch_claims: dict[str, int] = {}
        pilot_cfg.reserved_locals = dict(pilot_cfg.reserved_locals or {})

        with self._ad_client() as client:
            for row in unique_rows:
                row_user_type = resolve_row_user_type(
                    row, batch_mode=mode, default_user_type=user_type
                )
                ctx = _context(row_user_type)
                user = plan_user_reconcile(
                    row,
                    client,
                    user_type=row_user_type,
                    domain=ctx["domain"],
                    target_ou=ctx["target_ou"],
                    usage_location=usage_location,
                    extension_attribute1=ctx["ext_attr"],
                    extension_attribute2=ctx["ext_attr2"],
                    sam_max_length=sam_cfg["max_length"],
                    suffix_reserve=sam_cfg["suffix_reserve"],
                    suffix_strategy=suffix_strategy,
                    ms_np_allow_dialin=ms_np_allow_dialin,
                    student_identity_pilot=pilot_enabled,
                    pilot_config=pilot_cfg,
                    legacy_domain=legacy_domain,
                    exclude_ous=client.deprioritize_ous,
                )
                self._claim_in_batch(
                    user,
                    batch_claims,
                    client,
                    suffix_strategy=suffix_strategy,
                    sam_max_length=sam_cfg["max_length"],
                    pilot_cfg=pilot_cfg,
                )
                peers = name_groups[(row.fname.strip().lower(), row.lname.strip().lower())]
                if len(peers) > 1:
                    peer_ids = ", ".join(sorted({peer.student_id for peer in peers}))
                    user.flags.append("DUPLICATE_NAME_IN_CSV")
                    user.messages.append(
                        f"Duplicate name in CSV ({len(peers)} rows) — compare IDs: {peer_ids}"
                    )
                planned.append(user.to_dict())

        return planned, issues

    @staticmethod
    def _claim_in_batch(
        user: PlannedUser,
        claims: dict[str, int],
        client: ADClient,
        *,
        suffix_strategy: SuffixStrategy,
        sam_max_length: int,
        pilot_cfg: StudentPilotConfig,
    ) -> None:
        """Hold this row's address and username against later rows of the batch.

        A later row whose address an earlier one already plans goes to review:
        an address is a person's identity and which of two people keeps it is
        not something to decide by file order. A clash on the username alone
        is suffixed, the same way a clash with AD is, unless the username is
        fixed by an assigned address.
        """
        writes = {RowAction.CREATE.value, RowAction.MIGRATE.value}
        if user.action not in writes and user.suggested_action not in writes:
            return

        def hold(reason: str) -> None:
            user.status = RowStatus.NEEDS_REVIEW
            user.action = RowAction.SKIP.value
            user.suggested_action = RowAction.SKIP.value
            user.flags.append("DUPLICATE_IN_BATCH")
            user.messages.append(reason)

        addresses = {a.strip().casefold() for a in (user.mail, user.user_principal_name) if a.strip()}
        for address in addresses:
            if address in claims:
                hold(f"{address} is also planned for line {claims[address]} of this batch")
                return

        pilot_domain = pilot_cfg.domain.strip().lower().lstrip("@")
        on_pilot = (user.mail or "").lower().endswith("@" + pilot_domain)
        sam = (user.sam_account_name or "").strip()
        if sam and "sam:" + sam.casefold() in claims:
            other = claims["sam:" + sam.casefold()]
            fixed = on_pilot or "USES_SCHOOL_EMAIL" in user.flags or user.suggested_action == RowAction.MIGRATE.value
            if fixed:
                hold(f"Username '{sam}' is also planned for line {other} of this batch")
                return
            for suffix in _sam_suffixes(suffix_strategy, user.student_id):
                candidate = f"{truncate_for_suffix(sam, sam_max_length, len(suffix))}{suffix}"[:sam_max_length]
                if "sam:" + candidate.casefold() in claims or client.find_user_by_sam(candidate):
                    continue
                user.messages.append(
                    f"sAMAccountName suffixed to '{candidate}' — '{sam}' is planned for line {other} of this batch"
                )
                if "SAM_SUFFIXED" not in user.flags:
                    user.flags.append("SAM_SUFFIXED")
                user.sam_account_name = sam = candidate
                break
            else:
                hold(f"Username '{sam}' is also planned for line {other} of this batch, and no suffix is free")
                return

        for address in addresses:
            claims[address] = user.line_number
        if sam:
            claims["sam:" + sam.casefold()] = user.line_number
        if on_pilot:
            local = user.mail.partition("@")[0].casefold()
            pilot_cfg.reserved_locals[local] = str(user.student_id or "").strip().upper()

    def preview_paste_list(
        self,
        names_text: str,
        *,
        user_type: str = "student",
        suffix_strategy: SuffixStrategy = SuffixStrategy.NUMERIC,
        target_ou_override: str | None = None,
        student_identity_pilot: bool = True,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        from app.transform.paste_list import parse_paste_list

        rows, parse_issues = parse_paste_list(names_text)
        planned, dedupe_issues = self.preview_rows(
            rows,
            user_type=user_type,
            suffix_strategy=suffix_strategy,
            target_ou_override=target_ou_override,
            student_identity_pilot=student_identity_pilot,
        )
        return planned, [*parse_issues, *dedupe_issues]

    def _licensing_config(self) -> dict[str, Any]:
        return self.config.get("licensing", {}) or {}

    def assign_licenses_for_job(
        self,
        job: ImportJob,
        *,
        after_sync: bool = False,
        sync_wait: dict[str, Any] | None = None,
        require_sync_completed: bool = False,
    ) -> dict[str, Any]:
        """Assign M365 licenses to newly created accounts after Entra sync."""
        self.reload_config()
        license_cfg = self._licensing_config()
        if not license_cfg.get("enabled", False):
            return {"status": "skipped", "message": "Licensing disabled in config.yaml"}

        if require_sync_completed:
            wait_status = (sync_wait or {}).get("status")
            if wait_status != "completed":
                return {
                    "status": "failed",
                    "message": (
                        "License assignment skipped — AD Connect sync did not complete successfully. "
                        f"Sync wait: {wait_status or 'not run'}."
                    ),
                    "sync_wait": sync_wait,
                }

        entra_wait = self.wait_for_created_users_in_entra(job)
        if entra_wait.get("status") == "failed":
            return {
                "status": "failed",
                "message": entra_wait.get("message", "Entra readiness check failed"),
                "entra_wait": entra_wait,
            }
        # A timeout used to abandon the whole batch, so one account AD Connect
        # had not carried yet cost the licence of every account it had. Licence
        # the ones Entra can see and let the caller come back for the rest — the
        # second pass reads them as ALREADY_ASSIGNED, so retrying is free.
        pending_upns = {
            str(upn).strip().casefold() for upn in (entra_wait.get("pending") or []) if upn
        }

        graph = self._graph_client(required=False)
        if graph is None:
            return {
                "status": "failed",
                "message": (
                    "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                    "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET to assign licenses."
                ),
            }

        created_rows = [row for row in job.rows if row.get("status") == "CREATED"]
        if not created_rows:
            return {"status": "skipped", "message": "No newly created accounts to license"}

        try:
            subscribed_skus = graph.list_subscribed_skus()
        except Exception as exc:
            return {"status": "failed", "message": f"Could not read tenant SKUs: {exc}"}

        initial_wait = float(license_cfg.get("after_sync_wait_seconds", 20)) if after_sync else 0.0
        usage_label = str(license_cfg.get("usage_location_label") or "United States")
        results: list[dict[str, Any]] = []
        summary = {"ASSIGNED": 0, "ALREADY_ASSIGNED": 0, "FAILED": 0}

        for index, row in enumerate(created_rows):
            upn = str(row.get("user_principal_name") or row.get("mail") or "").strip()
            user_type = str(row.get("user_type") or "student").strip().lower()
            license_label = license_label_for_user_type(user_type, license_cfg)
            if not upn:
                result = {"status": "FAILED", "message": "Missing user principal name for license assignment"}
            elif upn.casefold() in pending_upns:
                # Known-absent from Entra: spending the per-account Graph wait on
                # it again would stall every account behind it in this pass.
                result = {
                    "status": "FAILED",
                    "message": (
                        f"{upn} is not in Entra yet — AD Connect has not carried it. "
                        "Retry licensing once the account appears."
                    ),
                }
            else:
                try:
                    result = assign_license_for_user(
                        graph,
                        upn=upn,
                        user_type=user_type,
                        license_cfg=license_cfg,
                        subscribed_skus=subscribed_skus,
                        wait_for_user=graph.wait_for_user_by_upn,
                        initial_wait_seconds=initial_wait if index == 0 else 0,
                    )
                except Exception as exc:
                    result = {"status": "FAILED", "message": str(exc)}

            summary[result["status"]] = summary.get(result["status"], 0) + 1
            row.setdefault("messages", [])
            row["license_sku"] = result.get("sku_name") or license_label
            if result["status"] in {"ASSIGNED", "ALREADY_ASSIGNED"}:
                row["license_status"] = result["status"]
                row["messages"].append(result["message"])
            else:
                row["license_status"] = "FAILED"
                row["messages"].append(
                    result.get("message")
                    or f"Failed to assign {license_label} ({usage_label})"
                )
            if result.get("sku_note"):
                row["messages"].append(result["sku_note"])
            results.append(
                {
                    "student_id": row.get("student_id"),
                    "user_principal_name": upn,
                    "user_type": user_type,
                    "license": license_label,
                    **result,
                }
            )

        job.summary["LICENSE_ASSIGNED"] = summary.get("ASSIGNED", 0)
        job.summary["LICENSE_ALREADY_ASSIGNED"] = summary.get("ALREADY_ASSIGNED", 0)
        job.summary["LICENSE_FAILED"] = summary.get("FAILED", 0)
        status = "completed"
        if summary.get("FAILED"):
            status = "partial" if summary.get("ASSIGNED") or summary.get("ALREADY_ASSIGNED") else "failed"
        payload = {
            "status": status,
            "results": results,
            "summary": summary,
            "entra_wait": entra_wait,
            # Every other exit from this method carries a `message` and this one
            # did not, so a run where no license was assigned reached the UI as a
            # bare "License assignment failed" while the reason sat in `results`
            # on a screen nobody opens. Distinct reasons, not the first one: a
            # batch usually fails for one reason, and when it does not, that is
            # the thing worth seeing.
            "message": _summarize_license_failures(results, summary),
        }
        return payload

    @staticmethod
    def _verify_write_target(client: ADClient, user: Any) -> str:
        """Confirm the account a row wants to write to is one Warden matched for it.

        The target DN arrives in the request body, so it is operator input, not
        something the server derived — an operator can now pin a specific account
        when a campus ID is on several. Re-deriving the candidate set here keeps
        that choice honest: a stale preview, an edited payload or a row whose
        accounts moved since preview cannot steer a write onto an unrelated
        object. Returns an error message, or "" when the target is legitimate.
        """
        target_dn = (user.ad_existing or {}).get("distinguished_name", "")
        if not target_dn:
            return "requires ad_existing.distinguished_name"

        # Matched by campus ID or by address — never by username alone. A row
        # flagged SAM_EXISTS_IN_AD carries an unrelated account that merely
        # holds the derived username, and writing this row's ID and mail onto
        # it would hand one person's identity to another.
        addresses = {a for a in (user.mail, user.user_principal_name) if a}
        allowed = {
            candidate.dn.strip().lower()
            for candidate in [
                *client.find_users_by_student_id(user.extension_attribute3 or user.student_id),
                *(match for address in addresses for match in client.find_users_by_mail(address)),
            ]
            if candidate.dn
        }

        if target_dn.strip().lower() not in allowed:
            return (
                f"{target_dn} is not one of the accounts matching this row — "
                "re-run the preview before writing"
            )
        return ""

    # ---------- the server-side gate on every row of a run ----------
    #
    # The rows a run executes come back from the browser. The planner ran on
    # the server, but between the preview and the run the operator edits the
    # grid (ID, names, username, mail, the action, which candidate to write
    # to) and anything else in the row could have been changed too — `status`,
    # `flags`, `target_ou`, the extension attributes. And AD moves on: a
    # preview from yesterday says nothing about the account helpdesk made this
    # morning. So nothing in a row is trusted as a *decision*. The gate
    # re-derives what configuration decides, and re-reads AD for everything
    # that makes a write safe. The dry run runs the same gate, so a rehearsal
    # refuses what the live run would.

    def _gate_context(self, student_identity_pilot: bool | None) -> dict[str, Any]:
        pilot_cfg = StudentPilotConfig.from_config(self.config)
        store = PilotReservationStore(self.audit.audit_dir)
        return {
            "claims": {},
            "pilot_cfg": pilot_cfg,
            "pilot_enabled": (
                bool(student_identity_pilot)
                if student_identity_pilot is not None
                else pilot_cfg.enabled
            ),
            "legacy_domain": str(self.config.get("domains", {}).get("student") or "mvsu.edu")
            .strip()
            .lower()
            .lstrip("@"),
            "store": store,
            "reservations": store.load(),
        }

    def _apply_server_fields(self, user: PlannedUser) -> str:
        """Overwrite the fields configuration decides; an error if the row cannot be placed."""
        user_type = str(user.user_type or "").strip().lower()
        domains = self.config.get("domains") or {}
        if user_type not in domains:
            return f"user type {user.user_type!r} is not one this install imports"
        user.user_type = user_type
        defaults = self.config.get("defaults") or {}
        ext1 = (defaults.get("extension_attribute1") or {}).get(user_type, "")
        ext2 = (defaults.get("extension_attribute2") or {}).get(user_type, "")
        user.extension_attribute1, user.extension_attribute2 = _extension_attrs_for_create(
            user_type=user_type,
            extension_attribute1=ext1,
            extension_attribute2=ext2,
        )
        user.usage_location = defaults.get("usage_location", "US")
        user.ms_np_allow_dialin = bool((self.config.get("import") or {}).get("ms_np_allow_dialin", True))
        # The campus ID is the dedup key and the password's first half; it is
        # one value, whichever field the grid edited.
        user.student_id = str(user.student_id or "").strip()
        user.extension_attribute3 = user.student_id
        if not user.student_id:
            return "the row has no campus ID"
        return ""

    def _target_ou_error(self, user: PlannedUser) -> str:
        ou = str(user.target_ou or "").strip()
        configured = {str(v).strip().lower() for v in (self.config.get("ous") or {}).values() if v}
        if ou.lower() in configured:
            return ""
        base = str((self.config.get("ad") or {}).get("base_dn") or "").strip().lower()
        # An operator may choose another OU at preview; it must still be an OU
        # inside this domain, not a container like CN=Users or a DC's OU.
        if (
            ou.lower().startswith("ou=")
            and base
            and ou.lower().endswith("," + base)
            and "ou=domain controllers" not in ou.lower()
        ):
            return ""
        return f"target OU {ou!r} is not an OU in this domain"

    def _preflight_row(self, client: ADClient, user: PlannedUser, action: RowAction, gate: dict[str, Any]) -> str:
        """Why this row must not run, re-checked against AD now; "" when it may.

        Runs for every action but SKIP, in the dry run and the live run alike.
        """
        error = self._apply_server_fields(user)
        if error:
            return error

        claims: dict[str, int] = gate["claims"]
        pilot_cfg: StudentPilotConfig = gate["pilot_cfg"]
        pilot_domain = pilot_cfg.domain.strip().lower().lstrip("@")
        mail = (user.mail or "").strip()
        upn = (user.user_principal_name or mail).strip()
        sam = (user.sam_account_name or "").strip()
        id_matches = client.find_users_by_student_id(user.student_id)

        def address_holders(exclude: str = "") -> list[str]:
            holders: list[str] = []
            for address in {a.casefold() for a in (mail, upn) if a}:
                holders += [dn for dn in client.find_address_holders(address) if dn.strip().lower() != exclude]
            return holders

        def batch_clash() -> str:
            for key in [*(f"addr:{a.casefold()}" for a in (mail, upn) if a), f"sam:{sam.casefold()}", f"id:{user.student_id.upper()}"]:
                if key in claims:
                    return f"{key.partition(':')[2]} is already used by line {claims[key]} of this run"
            return ""

        def reserved_for_someone_else(target_dn: str = "") -> str:
            if not mail.lower().endswith("@" + pilot_domain):
                return ""
            local = mail.partition("@")[0].casefold()
            store: PilotReservationStore = gate["store"]
            entries = gate["reservations"]
            own = store.for_account(target_dn, user.student_id, entries) if target_dn else None
            if own and str(own.get("local") or "").casefold() not in {"", local}:
                return f"this student was promised {own.get('local')}@{pilot_domain} in a sent notice"
            for entry in entries.values():
                if str(entry.get("local") or "").casefold() == local and (
                    str(entry.get("student_id") or "").strip().upper() != user.student_id.upper()
                ):
                    return f"{mail} was promised to another student in a sent notice"
            return ""

        if action == RowAction.CREATE:
            if not mail or not sam:
                return "a create needs a username and an address"
            if id_matches:
                dual_role = (
                    user.user_type == "student"
                    and mail.lower().endswith("@" + pilot_domain)
                    and all(_is_staff_account(match) for match in id_matches)
                )
                if not dual_role:
                    return f"campus ID {user.student_id} is already on {id_matches[0].dn}"
            holders = address_holders()
            if holders:
                return f"{holders[0]} already answers to {mail}"
            if client.find_user_by_sam(sam):
                return f"username '{sam}' is already taken in AD"
            error = self._target_ou_error(user) or batch_clash() or reserved_for_someone_else()
            if error:
                return error
            self._claim(user, claims, mail, upn, sam)
            return ""

        if action in {RowAction.UPDATE, RowAction.LINK, RowAction.FILL}:
            error = self._verify_write_target(client, user)
            if error:
                return f"{action.value} {error}"
            target = (user.ad_existing or {}).get("distinguished_name", "").strip().lower()
            if action != RowAction.FILL:
                # UPDATE/LINK write this row's address onto the target; it must
                # not already belong to some other object.
                holders = address_holders(exclude=target)
                if holders:
                    return f"{holders[0]} already answers to {mail}"
            return batch_clash()

        if action == RowAction.MIGRATE:
            if not pilot_cfg.should_use_pilot_for_id(user.student_id, pilot_enabled=gate["pilot_enabled"]):
                return "MIGRATE needs the students-domain pilot on for this campus ID"
            target_dn = (user.ad_existing or {}).get("distinguished_name", "").strip()
            target = next((m for m in id_matches if m.dn.strip().lower() == target_dn.lower()), None)
            if target is None:
                return "MIGRATE target is not the account holding this campus ID — re-run the preview"
            if _is_staff_account(target) or not _account_on_domain(target, gate["legacy_domain"]):
                return f"{target.dn} is not a legacy @{gate['legacy_domain']} student account"
            local, _, domain = mail.partition("@")
            if domain.lower() != pilot_domain or sam.casefold() != local.casefold() or upn.casefold() != mail.casefold():
                return f"MIGRATE must move the account to its own @{pilot_domain} address and matching username"
            holders = address_holders(exclude=target.dn.strip().lower())
            if holders:
                return f"{holders[0]} already answers to {mail}"
            sam_holder = client.find_user_by_sam(sam)
            if sam_holder and sam_holder.dn.strip().lower() != target.dn.strip().lower():
                return f"username '{sam}' is already taken in AD"
            error = batch_clash() or reserved_for_someone_else(target.dn)
            if error:
                return error
            # Write from what AD says now, not from the row's copy.
            user.ad_existing = {
                "distinguished_name": target.dn,
                "user_principal_name": target.user_principal_name,
                "mail": target.mail,
                "sam_account_name": target.sam_account_name,
            }
            self._claim(user, claims, mail, upn, sam)
            return ""

        return f"unknown action {action.value!r}"

    @staticmethod
    def _row_action(user: PlannedUser) -> tuple[RowAction, str]:
        raw = user.action or user.suggested_action or RowAction.SKIP.value
        try:
            return RowAction(raw), ""
        except ValueError:
            return RowAction.SKIP, f"unknown action {raw!r}"

    def _checked_preflight(self, client: ADClient, user: PlannedUser, action: RowAction, gate: dict[str, Any]) -> str:
        # An LDAP failure here is this row's failure, not the batch's: the rows
        # already written stay recorded, and the job is still saved.
        try:
            return self._preflight_row(client, user, action, gate)
        except Exception as exc:
            return f"could not check this row against AD: {exc}"

    @staticmethod
    def _claim(user: PlannedUser, claims: dict[str, int], mail: str, upn: str, sam: str) -> None:
        for address in {a.casefold() for a in (mail, upn) if a}:
            claims[f"addr:{address}"] = user.line_number
        claims[f"sam:{sam.casefold()}"] = user.line_number
        claims[f"id:{user.student_id.upper()}"] = user.line_number

    def _plan_write_actions(
        self, planned_users: list[Any], skip: set[int] | None = None
    ) -> dict[int, tuple[list[str], str]]:
        """Work out what each FILL/UPDATE/LINK row would actually write.

        A dry run that only echoes the action name is not much of a rehearsal —
        the operator still cannot see which attributes are about to change. This
        reads the target accounts and computes the same attribute set the live
        run would, without modifying anything.

        Best effort: if AD is unreachable the dry run still reports the actions,
        just without the per-row detail.
        """
        write_actions = {RowAction.UPDATE, RowAction.LINK, RowAction.FILL}
        targets: list[tuple[int, Any, str]] = []
        for index, user in enumerate(planned_users):
            if skip and index in skip:
                continue
            try:
                action = RowAction(user.action or user.suggested_action or RowAction.SKIP.value)
            except ValueError:
                continue
            if action not in write_actions:
                continue
            target_dn = (user.ad_existing or {}).get("distinguished_name", "")
            if target_dn:
                targets.append((index, user, target_dn))

        if not targets:
            return {}

        plans: dict[int, tuple[list[str], str]] = {}
        try:
            with self._ad_client() as client:
                for index, user, target_dn in targets:
                    action = RowAction(user.action or user.suggested_action)
                    # Same check the live run makes, so a rejected target shows up
                    # in the rehearsal rather than mid-batch.
                    target_error = self._verify_write_target(client, user)
                    if target_error:
                        plans[index] = ([], f"Would refuse {action.value}: {target_error}")
                        continue
                    try:
                        attrs = client.update_user(
                            target_dn,
                            given_name=user.given_name,
                            surname=user.surname,
                            display_name=user.display_name,
                            mail=user.mail,
                            user_principal_name=user.user_principal_name or user.mail,
                            extension_attribute1=user.extension_attribute1,
                            extension_attribute3=user.extension_attribute3,
                            extension_attribute9=user.extension_attribute9,
                            usage_location=user.usage_location,
                            link_only=action == RowAction.LINK,
                            fill_only=action == RowAction.FILL,
                            plan_only=True,
                        )
                    except Exception as exc:
                        plans[index] = ([], f"Could not read this account to plan {action.value}: {exc}")
                        continue
                    note = (
                        f"Would write: {', '.join(attrs)}"
                        if attrs
                        else "Would write nothing — every mapped attribute already has a value"
                    )
                    plans[index] = (attrs, note)
        except Exception as exc:
            # No AD: keep the dry run useful rather than failing it outright.
            return {index: ([], f"Could not plan writes: {exc}") for index, _u, _dn in targets}
        return plans

    def annotate_dry_run_licenses(self, job: ImportJob) -> None:
        license_cfg = self._licensing_config()
        if not license_cfg.get("enabled", False):
            return
        usage_label = str(license_cfg.get("usage_location_label") or "United States")
        for row in job.rows:
            if row.get("status") != "DRY_CREATE":
                continue
            user_type = str(row.get("user_type") or "student").strip().lower()
            license_label = license_label_for_user_type(user_type, license_cfg)
            row.setdefault("messages", [])
            row["messages"].append(
                f"Would assign {license_label} with usage location {usage_label} after Entra sync"
            )

    def execute_import(
        self,
        planned_users: list[PlannedUser],
        *,
        source_files: list[str],
        dry_run: bool,
        adsync_result: dict[str, Any] | None = None,
        run_type: str = "import",
        student_identity_pilot: bool | None = None,
        job: ImportJob | None = None,
        keep_running: bool = False,
    ) -> ImportJob:
        """Run the planned rows and record every one of them as it goes.

        The job is saved as running before the first write and checkpointed
        while rows are written, so a run cut short — a proxy timeout, a restart,
        a crash — leaves a record of what it did instead of accounts in AD and
        no job at all. `job` is passed by a background run, which created it up
        front to hand its id to the browser; `keep_running` leaves the job
        marked running at the end because that caller still has Banner, sync
        and licensing steps to do before the run is over.
        """
        self.reload_config()
        if job is None:
            job = self.audit.create_job(
                dry_run=dry_run,
                source_files=source_files,
                run_type=run_type,
                target_ou=planned_users[0].target_ou if planned_users else "",
            )
        total = len(planned_users)
        self._checkpoint(job, total)
        try:
            self._execute_rows(
                job,
                planned_users,
                dry_run=dry_run,
                adsync_result=adsync_result,
                student_identity_pilot=student_identity_pilot,
                total=total,
            )
        except Exception as exc:
            self.mark_import_failed(job, exc)
            raise
        self.audit.summarize(job)
        if keep_running:
            job.summary.update(
                {"PROGRESS_STATUS": "running", "PROGRESS_DONE": len(job.rows), "PROGRESS_TOTAL": total}
            )
        self.audit.save_job(job)
        return job

    #: Rows between checkpoints of a live run. Each checkpoint rewrites the row
    #: sidecar, so this trades a little disk for how much a crash can lose.
    CHECKPOINT_EVERY = 10

    def _checkpoint(self, job: ImportJob, total: int, *, status: str = "running") -> None:
        counts: dict[str, int] = {}
        for row in job.rows:
            key = str(row.get("status") or "UNKNOWN")
            counts[key] = counts.get(key, 0) + 1
        job.summary = {
            **counts,
            "PROGRESS_STATUS": status,
            "PROGRESS_DONE": len(job.rows),
            "PROGRESS_TOTAL": total,
        }
        self.audit.save_job_meta(job)

    def _record(self, job: ImportJob, payload: dict[str, Any], total: int) -> None:
        self.audit.append_event(job, payload)
        if len(job.rows) % self.CHECKPOINT_EVERY == 0:
            self._checkpoint(job, total)

    def mark_import_failed(self, job: ImportJob, exc: BaseException) -> None:
        """Record a run that stopped on an error outside any one row."""
        total = int((job.summary or {}).get("PROGRESS_TOTAL") or len(job.rows))
        self.audit.append_issue(
            job,
            {
                "code": "IMPORT_STOPPED",
                "message": (
                    f"The run stopped after {len(job.rows)} of {total} row(s): {exc}. "
                    "The rows recorded here were processed; the rest were not."
                ),
            },
        )
        self._checkpoint(job, total, status="failed")
        self.audit.save_job(job)

    def _execute_rows(
        self,
        job: ImportJob,
        planned_users: list[PlannedUser],
        *,
        dry_run: bool,
        adsync_result: dict[str, Any] | None,
        student_identity_pilot: bool | None,
        total: int,
    ) -> None:
        import_cfg = self.config["import"]
        gate = self._gate_context(student_identity_pilot)

        if dry_run:
            # The same gate the live run applies, so the rehearsal refuses what
            # the run would rather than showing DRY_CREATE for a row that fails.
            refused: dict[int, str] = {}
            try:
                with self._ad_client() as client:
                    for index, user in enumerate(planned_users):
                        action, error = self._row_action(user)
                        if not error and action != RowAction.SKIP:
                            error = self._checked_preflight(client, user, action, gate)
                        if error:
                            refused[index] = error
            except Exception as exc:
                for index, user in enumerate(planned_users):
                    if self._row_action(user)[0] != RowAction.SKIP:
                        refused[index] = f"could not check this row against AD: {exc}"
            plans = self._plan_write_actions(planned_users, skip=set(refused))
            for index, user in enumerate(planned_users):
                payload = user.to_dict()
                payload["status"] = f"DRY_{user.action}"
                if index in refused:
                    payload["status"] = RowStatus.FAILED.value
                    payload["messages"] = [*user.messages, f"Would refuse: {refused[index]}"]
                    self.audit.append_event(job, payload)
                    continue
                plan = plans.get(index)
                if plan is not None:
                    attrs, note = plan
                    payload["attributes_written"] = ", ".join(attrs)
                    payload["messages"] = [*user.messages, note]
                self.audit.append_event(job, payload)
            self.annotate_dry_run_licenses(job)
            job.adsync = adsync_result
            return

        with self._ad_client() as client:
            for user in planned_users:
                action, error = self._row_action(user)

                if not error and action == RowAction.SKIP:
                    payload = user.to_dict()
                    payload["status"] = RowStatus.SKIPPED.value
                    payload["messages"] = [*user.messages, "Skipped by reconcile action"]
                    self._record(job, payload, total)
                    continue

                if not error:
                    error = self._checked_preflight(client, user, action, gate)
                payload = user.to_dict()
                if error:
                    payload["status"] = RowStatus.FAILED.value
                    payload["messages"] = [*user.messages, f"Refused: {error}"]
                    self._record(job, payload, total)
                    continue

                if action in {RowAction.UPDATE, RowAction.LINK, RowAction.FILL}:
                    target_dn = (user.ad_existing or {}).get("distinguished_name", "")
                    try:
                        written = client.update_user(
                            target_dn,
                            given_name=user.given_name,
                            surname=user.surname,
                            display_name=user.display_name,
                            mail=user.mail,
                            user_principal_name=user.user_principal_name or user.mail,
                            extension_attribute1=user.extension_attribute1,
                            extension_attribute3=user.extension_attribute3,
                            extension_attribute9=user.extension_attribute9,
                            usage_location=user.usage_location,
                            link_only=action == RowAction.LINK,
                            fill_only=action == RowAction.FILL,
                        )
                        payload["status"] = {
                            RowAction.LINK: RowStatus.LINKED.value,
                            RowAction.FILL: RowStatus.FILLED.value,
                        }.get(action, RowStatus.UPDATED.value)
                        payload["distinguished_name"] = target_dn
                        # Record exactly which attributes were touched, so the job
                        # report answers "what did this change?" without re-reading AD.
                        payload["attributes_written"] = ", ".join(written)
                        if action == RowAction.FILL:
                            note = (
                                f"Filled empty attributes: {', '.join(written)}"
                                if written
                                else "Nothing to fill — every mapped attribute already had a value"
                            )
                        elif action == RowAction.LINK:
                            note = "Linked source identifiers to existing AD account"
                        else:
                            note = "Updated existing AD account from the source export"
                        payload["messages"] = [*user.messages, note]
                    except Exception as exc:
                        payload["status"] = RowStatus.FAILED.value
                        payload["messages"] = [*user.messages, str(exc)]
                    self._record(job, payload, total)
                    continue

                if action == RowAction.MIGRATE:
                    # Eligibility (pilot on, legacy student account holding this
                    # ID, the address and username free, any promised address
                    # honoured) was re-derived by the gate above — not read from
                    # the row's PILOT_MIGRATION flag, which the browser sends.
                    target_dn = (user.ad_existing or {}).get("distinguished_name", "")
                    if not target_dn:
                        payload["status"] = RowStatus.FAILED.value
                        payload["messages"] = [*user.messages, "MIGRATE requires ad_existing.distinguished_name"]
                        self._record(job, payload, total)
                        continue
                    try:
                        existing = user.ad_existing or {}
                        new_local, _, new_domain = user.mail.partition("@")
                        plan = build_migration_plan(
                            {
                                "user_principal_name": existing.get("user_principal_name", ""),
                                "mail": existing.get("mail", ""),
                                "sam_account_name": existing.get("sam_account_name", ""),
                                "proxy_addresses": client.get_proxy_addresses(target_dn),
                            },
                            new_local=new_local,
                            pilot_domain=new_domain,
                        )
                        proxy_addresses = plan["proxy_addresses_after"]
                        payload["legacy_aliases"] = plan["legacy_aliases"]
                        # One modify for the whole identity — see the pilot
                        # migration service for what two writes left behind.
                        client.update_user_attributes(
                            target_dn,
                            {
                                "sAMAccountName": user.sam_account_name,
                                "userPrincipalName": user.user_principal_name or user.mail,
                                "mail": user.mail,
                                "proxyAddresses": list(proxy_addresses),
                            },
                        )
                        payload["status"] = RowStatus.MIGRATED.value
                        payload["distinguished_name"] = target_dn
                        try:
                            PilotReservationStore(self.audit.audit_dir).release(target_dn, user.student_id)
                        except Exception:  # migrated; a stale promise only blocks one name
                            pass
                        payload["messages"] = [
                            *user.messages,
                            f"Migrated to pilot identity {user.mail}",
                        ]
                    except Exception as exc:
                        payload["status"] = RowStatus.FAILED.value
                        payload["messages"] = [*user.messages, str(exc)]
                    self._record(job, payload, total)
                    continue

                if user.status in {RowStatus.FAILED, RowStatus.DUPLICATE_ID}:
                    payload["status"] = RowStatus.SKIPPED.value
                    payload["messages"] = [*user.messages, "Skipped — row not eligible for create"]
                    self._record(job, payload, total)
                    continue

                try:
                    dn = client.create_user(
                        target_ou=user.target_ou,
                        sam_account_name=user.sam_account_name,
                        user_principal_name=user.user_principal_name,
                        given_name=user.given_name,
                        surname=user.surname,
                        display_name=user.display_name,
                        mail=user.mail,
                        password=user.password,
                        extension_attribute1=user.extension_attribute1,
                        extension_attribute2=user.extension_attribute2,
                        extension_attribute3=user.extension_attribute3,
                        extension_attribute9=user.extension_attribute9,
                        usage_location=user.usage_location,
                        account_enabled=import_cfg.get("account_enabled", True),
                        force_password_change=import_cfg.get("force_password_change", False),
                        ms_np_allow_dialin=user.ms_np_allow_dialin,
                    )
                    payload["status"] = RowStatus.CREATED.value
                    payload["distinguished_name"] = dn
                    payload["messages"] = [*user.messages, "User created in Active Directory"]
                except Exception as exc:
                    payload["status"] = RowStatus.FAILED.value
                    payload["messages"] = [*user.messages, str(exc)]

                self._record(job, payload, total)

        job.adsync = adsync_result
        StudentSsoDocumentService(self.config, self.audit).generate_for_job(job)
        # Ordering matters: the notice attaches the PDF the pass above just wrote.
        AccountNotificationService(self.config, self.audit).notify_for_job(job)

    def log_adsync_job(self, result: dict[str, Any]) -> ImportJob:
        """Persist a standalone AD Connect sync run in job history."""
        self.reload_config()
        status = str(result.get("status") or "").lower()
        wait = result.get("wait") or {}
        wait_status = str(wait.get("status") or "").lower()

        if wait_status == "timeout":
            row_status = "TIMEOUT"
        elif wait_status == "completed":
            row_status = "COMPLETED"
        elif status == "already_running":
            row_status = "ALREADY_RUNNING"
        elif status == "started":
            row_status = "STARTED"
        elif status == "failed":
            row_status = "FAILED"
        else:
            row_status = status.upper() or "UNKNOWN"

        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="adsync",
            target_ou="",
        )
        self.audit.append_event(
            job,
            {
                "status": row_status,
                "policy_type": result.get("policy_type", ""),
                "execution": result.get("execution", ""),
                "target_host": result.get("target_host", ""),
                "host": result.get("host", ""),
                "message": result.get("message", ""),
                "wait_status": wait_status.upper() if wait_status else "",
                "waited_seconds": wait.get("waited_seconds"),
                "progress": wait.get("progress", ""),
                "last_successful_sync": wait.get("last_successful_sync", ""),
            },
        )
        job.adsync = result
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def save_preview_report(
        self,
        *,
        planned_rows: list[dict[str, Any]],
        issues: list[dict[str, Any]],
        source_files: list[str],
        target_ou: str,
    ) -> ImportJob:
        self.reload_config()
        job = self.audit.create_job(
            dry_run=False,
            source_files=source_files,
            run_type="preview",
            target_ou=target_ou,
        )
        for row in planned_rows:
            self.audit.append_event(job, row)
        for issue in issues:
            self.audit.append_issue(job, issue)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job


def dicts_to_planned_users(rows: list[dict[str, Any]]) -> list[PlannedUser]:
    planned: list[PlannedUser] = []
    for row in rows:
        # Always regenerate server-side — never trust a password from the client payload.
        password = build_password(row["student_id"], row["given_name"], row["surname"])
        planned.append(
            PlannedUser(
                source_file=row["source_file"],
                line_number=row["line_number"],
                student_id=row["student_id"],
                user_type=row["user_type"],
                given_name=row["given_name"],
                surname=row["surname"],
                display_name=row["display_name"],
                sam_account_name=row["sam_account_name"],
                user_principal_name=row["user_principal_name"],
                mail=row["mail"],
                password=password,
                extension_attribute1=row["extension_attribute1"],
                extension_attribute2=row.get("extension_attribute2", ""),
                extension_attribute3=row["extension_attribute3"],
                extension_attribute9=row["extension_attribute9"],
                usage_location=row["usage_location"],
                target_ou=row["target_ou"],
                phone_area_code1=row.get("phone_area_code1", ""),
                phone_number1=row.get("phone_number1", ""),
                finaid=row.get("finaid", ""),
                work1=row.get("work1", ""),
                ms_np_allow_dialin=row.get("ms_np_allow_dialin", True),
                status=RowStatus(row.get("status", RowStatus.READY.value)),
                flags=row.get("flags", []),
                messages=row.get("messages", []),
                action=row.get("action", RowAction.CREATE.value),
                suggested_action=row.get("suggested_action", row.get("action", RowAction.CREATE.value)),
                ad_existing=row.get("ad_existing"),
                ad_candidates=row.get("ad_candidates", []),
            )
        )
    return planned
