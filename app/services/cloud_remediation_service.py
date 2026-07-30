from __future__ import annotations

import logging
import threading
from enum import Enum
from typing import Any

from app.audit.logger import ImportJob, build_audit_logger
from app.azure.graph_client import GraphDirectoryClient
from app.config import get_settings, load_yaml_config, project_root

logger = logging.getLogger(__name__)

_LOG_EVERY_LARGE = 25


def _progress_save_interval(total: int) -> int:
    """Save often enough for small batches; throttle disk writes on large runs."""
    if total <= 50:
        return 1
    if total <= 500:
        return 5
    return 25


def _log_interval(total: int) -> int:
    if total <= 50:
        return 1
    return _LOG_EVERY_LARGE

_REMEDIATION_LOCK = threading.Lock()
_ACTIVE_JOB_ID: str | None = None


class CloudRemediationAction(str, Enum):
    DELETE = "DELETE"
    DISABLE = "DISABLE"  # legacy alias — treated as DELETE
    RESTORE = "RESTORE"
    # Distinct from RESTORE, which pulls an object back out of the deleted-users
    # recycle bin. An account that is merely disabled was never deleted: it is
    # sitting there with accountEnabled false, and restore has nothing to undo.
    ENABLE = "ENABLE"


def _explain_graph_failure(
    message: str,
    *,
    client: GraphDirectoryClient | None,
    cloud_id: str,
) -> str:
    """Turn a bare Graph refusal into something an operator can act on.

    `Authorization_RequestDenied` has two very different causes that read
    identically: the app registration is missing User.ReadWrite.All, or the
    target is a protected object — Entra refuses application-permission writes
    against directory-role holders however the app is consented. The first
    fails every row in the batch; the second fails exactly the admins in it.

    So it asks. One extra call, only on this error, and only when a live client
    is in hand; if the lookup itself fails the operator still gets both
    possibilities rather than an exception on top of an exception.
    """
    if "Authorization_RequestDenied" not in message:
        return message

    roles: list[str] = []
    if client is not None and cloud_id:
        try:
            roles = client.directory_roles_for(cloud_id)
        except Exception:  # noqa: BLE001 - diagnosis is best-effort by design
            logger.debug("Could not read directory roles for %s", cloud_id, exc_info=True)

    if roles:
        return (
            f"{message} — this account holds the {', '.join(roles)} role. Entra will not let an "
            "application change or delete a directory-role holder. Remove the role assignment "
            "first, or do it in the Entra portal as a Global Administrator."
        )
    return (
        f"{message} — either the account holds a directory role (Entra protects role holders from "
        "application writes) or the app registration is missing User.ReadWrite.All. If other rows "
        "in this job succeeded it is the former; if everything failed, run "
        "scripts/check_graph_permissions.py."
    )


class CloudRemediationService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())

    def active_job_id(self) -> str | None:
        with _REMEDIATION_LOCK:
            return _ACTIVE_JOB_ID

    def _graph_client(self) -> GraphDirectoryClient:
        if not all(
            [
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            ]
        ):
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )
        return GraphDirectoryClient(
            self.settings.azure_tenant_id,
            self.settings.azure_client_id,
            self.settings.azure_client_secret,
        )

    def _create_job(self, *, dry_run: bool, total: int) -> ImportJob:
        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="cloud_remediate",
            target_ou="Entra ID",
        )
        job.summary = {
            "PROGRESS_STATUS": "running",
            "PROGRESS_DONE": 0,
            "PROGRESS_TOTAL": total,
        }
        return job

    def _status_counts(self, job: ImportJob) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in job.rows:
            status = str(row.get("status", "UNKNOWN"))
            counts[status] = counts.get(status, 0) + 1
        return counts

    def _save_progress(self, job: ImportJob) -> None:
        counts = self._status_counts(job)
        total = int(job.summary.get("PROGRESS_TOTAL", len(job.rows)) or 0)
        done = len(job.rows)
        job.summary = {
            "PROGRESS_STATUS": "running",
            "PROGRESS_DONE": done,
            "PROGRESS_TOTAL": total,
            **counts,
        }
        self.audit.save_job_meta(job)

    def _mark_failed(self, job: ImportJob, message: str) -> None:
        counts = self._status_counts(job)
        total = int(job.summary.get("PROGRESS_TOTAL", len(job.rows)) or 0)
        job.summary = {
            "PROGRESS_STATUS": "failed",
            "PROGRESS_DONE": len(job.rows),
            "PROGRESS_TOTAL": total,
            **counts,
        }
        job.issues.append({"code": "CLOUD_REMEDIATE_FAILED", "message": message})
        self.audit.save_job(job)

    def start_background(self, actions: list[dict[str, Any]], *, dry_run: bool) -> ImportJob:
        global _ACTIVE_JOB_ID
        if not actions:
            raise ValueError("Select at least one cloud audit row with an Entra object ID.")

        with _REMEDIATION_LOCK:
            if _ACTIVE_JOB_ID:
                raise ValueError(
                    f"Cloud remediation already running (job {_ACTIVE_JOB_ID}). "
                    "Wait for it to finish or check History."
                )
            job = self._create_job(dry_run=dry_run, total=len(actions))
            _ACTIVE_JOB_ID = job.job_id

        self.audit.save_job_meta(job)
        logger.info(
            "Cloud remediation queued job=%s dry_run=%s accounts=%d",
            job.job_id,
            dry_run,
            len(actions),
        )

        thread = threading.Thread(
            target=self._run_background,
            args=(job.job_id, actions, dry_run),
            name=f"cloud-remediate-{job.job_id[:8]}",
            daemon=True,
        )
        thread.start()
        return job

    def _run_background(self, job_id: str, actions: list[dict[str, Any]], dry_run: bool) -> None:
        global _ACTIVE_JOB_ID
        try:
            self.reload_config()
            job = self.audit.load_job(job_id)
            if job is None:
                raise RuntimeError(f"Job {job_id} not found")
            self._execute(job, actions, dry_run=dry_run)
        except Exception as exc:
            logger.exception("Cloud remediation job %s failed", job_id)
            job = self.audit.load_job(job_id)
            if job is not None:
                self._mark_failed(job, str(exc))
        finally:
            with _REMEDIATION_LOCK:
                if _ACTIVE_JOB_ID == job_id:
                    _ACTIVE_JOB_ID = None

    def enable_accounts(self, actions: list[dict[str, Any]], *, dry_run: bool) -> ImportJob:
        """Set accountEnabled = true on cloud accounts.

        Its own entry point rather than another action on the remediation
        endpoint: that route is classified `entra.delete`, and an operator who
        may switch an account back on should not need the permission that lets
        them remove one. Runs in the foreground — this is one PATCH per account
        with no recycle-bin semantics to wait on.
        """
        self.reload_config()
        if not actions:
            raise ValueError("Select at least one cloud account with an Entra object ID.")
        stamped = [{**item, "action": CloudRemediationAction.ENABLE.value} for item in actions]
        job = self._create_job(dry_run=dry_run, total=len(stamped))
        self._execute(job, stamped, dry_run=dry_run)
        return job

    def execute(self, actions: list[dict[str, Any]], *, dry_run: bool) -> ImportJob:
        self.reload_config()
        if not actions:
            raise ValueError("Select at least one cloud audit row with an Entra object ID.")
        job = self._create_job(dry_run=dry_run, total=len(actions))
        self._execute(job, actions, dry_run=dry_run)
        return job

    def _execute(self, job: ImportJob, actions: list[dict[str, Any]], *, dry_run: bool) -> None:
        total = len(actions)
        client = None if dry_run else self._graph_client()
        mode = "dry-run delete" if dry_run else "live delete"
        save_every = _progress_save_interval(total)
        log_every = _log_interval(total)
        logger.info(
            "Cloud remediation started job=%s mode=%s accounts=%d",
            job.job_id,
            mode,
            total,
        )

        for index, item in enumerate(actions, start=1):
            row = self._process_action(item, client=client, dry_run=dry_run)
            self.audit.append_event(job, row)

            if index == 1 or index % log_every == 0 or index == total:
                counts = self._status_counts(job)
                logger.info(
                    "Cloud remediation job=%s progress %d/%d deleted=%d dry=%d failed=%d",
                    job.job_id[:8],
                    index,
                    total,
                    counts.get("DELETED", 0),
                    counts.get("DRY_DELETE", 0),
                    counts.get("FAILED", 0),
                )

            if index % save_every == 0 or index == total:
                self._save_progress(job)

        counts = self.audit.summarize(job)
        counts["PROGRESS_STATUS"] = "completed"
        counts["PROGRESS_DONE"] = total
        counts["PROGRESS_TOTAL"] = total
        job.summary = counts
        self.audit.save_job(job)
        logger.info(
            "Cloud remediation completed job=%s deleted=%d dry=%d failed=%d",
            job.job_id,
            counts.get("DELETED", 0),
            counts.get("DRY_DELETE", 0),
            counts.get("FAILED", 0),
        )

    def _process_action(
        self,
        item: dict[str, Any],
        *,
        client: GraphDirectoryClient | None,
        dry_run: bool,
    ) -> dict[str, Any]:
        action_raw = str(item.get("action", CloudRemediationAction.DELETE.value)).strip().upper()
        if action_raw == CloudRemediationAction.DISABLE.value:
            action_raw = CloudRemediationAction.DELETE.value
        action = CloudRemediationAction(action_raw)
        cloud_id = (item.get("cloud_id") or "").strip()
        row = {
            "action": action.value,
            "cloud_id": cloud_id,
            "display_name": item.get("display_name", ""),
            "mail": item.get("mail", ""),
            "user_principal_name": item.get("user_principal_name", ""),
            "category": item.get("category", ""),
            "on_premises_sync_enabled": item.get("on_premises_sync_enabled"),
            "distinguished_name": item.get("distinguished_name", ""),
            "soft_deleted": item.get("soft_deleted"),
        }

        if not cloud_id:
            row["status"] = "FAILED"
            row["details"] = "cloud_id is required"
            row["messages"] = [row["details"]]
            return row

        try:
            if action == CloudRemediationAction.RESTORE:
                if dry_run:
                    detail = "Would restore account from Entra deleted users recycle bin"
                    row["status"] = "DRY_RESTORE"
                    row["details"] = detail
                    row["messages"] = [detail]
                else:
                    assert client is not None
                    client.restore_deleted_user(cloud_id)
                    detail = "Account restored from Entra deleted users recycle bin"
                    row["status"] = "RESTORED"
                    row["details"] = detail
                    row["messages"] = [detail]
            elif action == CloudRemediationAction.ENABLE:
                # A synced account takes accountEnabled from on-premises AD, so
                # flipping it here reads as success and is quietly reverted by
                # the next AD Connect cycle. Refuse and name the real fix.
                if row.get("on_premises_sync_enabled"):
                    raise ValueError(
                        "Account is synced from on-premises AD — Entra takes accountEnabled from "
                        "AD Connect and would revert this on the next sync. Enable it on-premises "
                        "instead (Users → Directory → Enable accounts)."
                    )
                if dry_run:
                    detail = "Would set accountEnabled = true in Entra ID"
                    row["status"] = "DRY_ENABLE"
                    row["details"] = detail
                    row["messages"] = [detail]
                else:
                    assert client is not None
                    client.set_account_enabled(cloud_id, enabled=True)
                    detail = "Account enabled in Entra ID"
                    row["status"] = "ENABLED"
                    row["details"] = detail
                    row["messages"] = [detail]
            elif action == CloudRemediationAction.DELETE:
                if dry_run:
                    detail = "Would soft-delete account in Entra ID (deleted users recycle bin ~30 days)"
                    if row.get("on_premises_sync_enabled"):
                        detail += " — hybrid-synced; remove on-premises first or Graph may reject"
                    row["status"] = "DRY_DELETE"
                    row["details"] = detail
                    row["messages"] = [detail]
                else:
                    assert client is not None
                    client.delete_user(cloud_id)
                    detail = "Account soft-deleted in Entra ID (deleted users recycle bin ~30 days)"
                    if row.get("on_premises_sync_enabled"):
                        detail += " — if hybrid-synced, remove on-premises to prevent re-provision"
                    row["status"] = "DELETED"
                    row["details"] = detail
                    row["messages"] = [detail]
            else:
                raise ValueError(f"Unsupported action: {action.value}")
        except Exception as exc:
            row["status"] = "FAILED"
            row["details"] = _explain_graph_failure(str(exc), client=client, cloud_id=cloud_id)
            row["messages"] = [row["details"]]

        return row
