from __future__ import annotations

import asyncio
import contextvars
import hashlib
import io
import logging
import os
import shutil
import threading
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.ad.client import build_ad_config, tls_posture
from app.ad.sync import SyncPolicyType
from app.audit.logger import (
    REPORT_CATALOG,
    AuditLogger,
    build_audit_logger,
    report_details,
    report_route_name,
)
from app.audit.student_emails import STUDENT_EMAIL_RUN_TYPES, student_email_entries
from app.config import load_yaml_config, project_root
from app.config_store import EDITABLE_PATHS
from app.preferences.store import (
    OPERATIONAL_PATHS,
    PREFERENCE_PATHS,
    PreferenceError,
    effective_settings,
    for_current_operator,
    global_defaults,
    load_preferences,
    save_preferences,
)
from app import server_update
from app.security import runtime
from app.security.identity import current_operator
from app.security.permissions import ARTIFACT_DOWNLOAD, USER_UPDATE
from app.services.banner_email_service import BannerEmailService
from app.security.dry_run import DryRunnable
from app.security.sessions import session_store
from app.server_process import schedule_server_restart, server_status
from app.server_supervision import MODE_BARE, detect_supervision, request_supervisor_restart
from app.services.ad_audit_service import AdAuditService
from app.services.ad_recycle_service import AdRecycleService
from app.services.cloud_alias_service import CloudAliasService
from app.services.cloud_audit_service import CloudAuditService
from app.services.cloud_remediation_service import CloudRemediationService
from app.services.directory_service import (
    IMPORT_LAYOUTS,
    DirectoryService,
    build_filters as build_directory_filters,
)
from app.services.import_service import ImportService, MixedBatchError, dicts_to_planned_users
from app.services.license_service import LicenseService
from app.services.remediation_service import RemediationService
from app.services.snapshot_service import SnapshotService
from app.services.sso_dispatch_service import ADDRESS_CAMPUS, SsoDispatchService
from app.services.student_pilot_migration_service import (
    StudentPilotMigrationService,
    migration_banner_candidates,
)
from app.services.pilot_notice_service import PilotMigrationNoticeService
from app.services.sync_health_service import SyncHealthService
from app.services.user_editor_service import UserEditorService
from app.transform.source_parser import parse_source_csv, summarize_batch_formats
from app.transform.sync_errors import HEAL_ACTIONS
from app.transform.planner import SuffixStrategy
from app.transform.reconcile import summarize_duplicate_ids

router = APIRouter(prefix="/api")


def get_service() -> ImportService:
    return ImportService()


def get_audit_service() -> AdAuditService:
    return AdAuditService()

def get_ad_recycle_service() -> AdRecycleService:
    return AdRecycleService()


def get_remediation_service() -> RemediationService:
    return RemediationService()


def get_snapshot_service() -> SnapshotService:
    return SnapshotService()


def get_user_editor_service() -> UserEditorService:
    return UserEditorService()


def get_directory_service() -> DirectoryService:
    return DirectoryService()


def get_student_pilot_migration_service() -> StudentPilotMigrationService:
    return StudentPilotMigrationService()


def get_pilot_notice_service() -> PilotMigrationNoticeService:
    return PilotMigrationNoticeService()


def get_cloud_alias_service() -> CloudAliasService:
    return CloudAliasService()


def get_cloud_audit_service() -> CloudAuditService:
    return CloudAuditService()


def get_sync_health_service() -> SyncHealthService:
    return SyncHealthService()


def get_license_service() -> LicenseService:
    return LicenseService()


def get_cloud_remediation_service() -> CloudRemediationService:
    return CloudRemediationService()


def get_sso_dispatch_service() -> SsoDispatchService:
    return SsoDispatchService()


def _email_domain_for_user_type(user_type: str) -> str:
    config = load_yaml_config(project_root() / "config.yaml")
    domains = config.get("domains", {})
    return domains.get(user_type) or domains.get("student") or "mvsu.edu"


async def _read_and_parse_csv(
    upload: UploadFile,
    *,
    user_type: str = "student",
) -> tuple[list, list, str]:
    content = await upload.read()
    source_name = upload.filename or "upload.csv"
    domain = _email_domain_for_user_type(user_type)
    rows, issues = parse_source_csv(io.BytesIO(content), source_name, email_domain=domain)
    if rows:
        # A file whose detected format differs from the requested user_type
        # (e.g. a staff CSV in a mixed batch) normalizes assigned emails against
        # its own format's domain.
        detected = rows[0].csv_format
        detected_domain = _email_domain_for_user_type(detected)
        if detected != user_type and detected_domain != domain:
            rows, issues = parse_source_csv(
                io.BytesIO(content), source_name, email_domain=detected_domain
            )
    return rows, issues, source_name


def _mixed_batch_http_error(exc: MixedBatchError) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail={
            "error": "MIXED_BATCH",
            "message": str(exc),
            "files": exc.formats,
        },
    )


class RemediationRequest(DryRunnable):
    actions: list[dict[str, Any]]
    target_ou: str = ""


class AccountDeleteRequest(DryRunnable):
    accounts: list[dict[str, Any]]


class AccountEnableRequest(DryRunnable):
    accounts: list[dict[str, Any]]
    # Where the account should land. Empty means enable in place — AD does not
    # record which OU an account was retired from, so there is no sane default
    # to guess and the caller has to say.
    target_ou: str = ""


class SnapshotRefreshRequest(BaseModel):
    search_base: str = ""


def _job_response(job, *, include_rows: bool = True) -> dict[str, Any]:
    reports = job.report_paths()
    row_count = len(job.rows)
    payload = {
        "job_id": job.job_id,
        "created_at": job.created_at,
        "run_type": job.run_type,
        "dry_run": job.dry_run,
        "source_files": job.source_files,
        "target_ou": job.target_ou,
        "summary": job.summary,
        "issues": job.issues,
        "adsync": job.adsync,
        "licensing": job.licensing,
        # A background import's result is read back from the job, so anything
        # the run reports has to live on it.
        "banner": getattr(job, "banner", None),
        "artifacts": getattr(job, "artifacts", []),
        "document_summary": getattr(job, "document_summary", {}),
        "notification_summary": getattr(job, "notification_summary", {}),
        "operator": getattr(job, "operator", {}),
        "correlation_id": getattr(job, "correlation_id", ""),
        "reports": reports,
        "report_urls": {
            key: f"/api/jobs/{job.job_id}/report/{report_route_name(key)}" for key in reports
        },
        "report_details": report_details(list(reports)),
        "row_count": row_count,
    }
    if include_rows:
        payload["rows"] = job.rows
    else:
        payload["rows"] = []
        payload["rows_omitted"] = row_count > 0
        payload["rows_external"] = row_count > 0
    return payload


def _get_audit() -> AuditLogger:
    return build_audit_logger(load_yaml_config(project_root() / "config.yaml"), project_root())


class ImportRequest(DryRunnable):
    planned_rows: list[dict[str, Any]]
    source_files: list[str] = Field(default_factory=list)
    # Return the job id at once and run in a server thread; follow the job.
    background: bool = False
    run_adsync: bool = False
    assign_license: bool = True
    adsync_policy: SyncPolicyType | None = None
    student_identity_pilot: bool | None = None
    post_banner: bool | None = None


class PasteListPreviewRequest(BaseModel):
    names_text: str
    user_type: str = "student"
    suffix_strategy: SuffixStrategy = SuffixStrategy.NUMERIC
    target_ou: str = ""
    student_identity_pilot: bool = True


def should_run_adsync_on_import(
    *,
    dry_run: bool,
    run_adsync: bool,
    assign_license: bool,
    auto_sync_after_import: bool,
) -> bool:
    """Gate server-side sync on POST /import.

    Staged live import step 1 sends run_adsync=false and assign_license=false so the
    client can run sync + licensing with progress UI. auto_sync_after_import must not
    override an explicit staged create-only request.
    """
    if dry_run:
        return False
    if run_adsync:
        return True
    return bool(assign_license and auto_sync_after_import)


def should_post_banner_on_import(
    *,
    dry_run: bool,
    post_banner: bool | None,
    auto_post_after_import: bool,
) -> bool:
    """Gate the Banner post on POST /import.

    A dry run never posts, whatever was asked: its accounts do not exist, and
    Banner is the system of record rather than a scratch pad.

    Otherwise an explicit `post_banner` decides — including an explicit `false`,
    which is why the field is tri-state. Staged live import sends its steps
    separately, and a configured default must not turn a deliberate
    create-only request into a write against the SIS. Only when the caller
    expressed no opinion does the operator's default apply.
    """
    if dry_run:
        return False
    if post_banner is not None:
        return bool(post_banner)
    return bool(auto_post_after_import)


class SettingsUpdateRequest(BaseModel):
    updates: dict[str, Any]


class UserEditRequest(DryRunnable):
    distinguished_name: str
    updates: dict[str, Any]


class UserHealRequest(DryRunnable):
    distinguished_name: str
    keep_aliases: list[str] = Field(default_factory=list)
    run_adsync: bool = False


class UserBulkHealRequest(DryRunnable):
    distinguished_names: list[str] = Field(default_factory=list)
    run_adsync: bool = False


class UcidFillRequest(DryRunnable):
    distinguished_names: list[str] = Field(default_factory=list, max_length=500)


class UserRenameRequest(DryRunnable):
    distinguished_name: str
    given_name: str
    surname: str
    heal_proxies: bool = True
    keep_aliases: list[str] = Field(default_factory=list)
    run_adsync: bool = False


class UserPasswordResetRequest(DryRunnable):
    """A password reset for one on-prem account.

    `new_password` is read in `custom` mode and is the only field in the API
    that carries a credential inbound. It is passed straight to the service,
    never returned, and never written to a job row or a report — see
    `UserEditorService.reset_password`.
    """

    distinguished_name: str
    mode: str = "formula"
    new_password: str = ""
    force_change: bool = False


class UserCloudCheckRequest(BaseModel):
    distinguished_name: str = ""
    cloud_id: str = ""


class UserCloudFixRequest(DryRunnable):
    distinguished_name: str = ""
    cloud_id: str = ""


class UserAuthPhoneRequest(DryRunnable):
    distinguished_name: str = ""
    cloud_id: str = ""
    phone_number: str
    phone_type: str = "mobile"
    acknowledge_risk: bool = False


class CloudAliasRemediationRequest(DryRunnable):
    rows: list[dict[str, Any]]


class LicenseAssignRequest(DryRunnable):
    """The rows the operator kept from a preview, and the license to give them.

    Rows travel back rather than ids because the assignment is validated against
    what the preview decided: only rows it marked READY (or already assigned) are
    eligible, and the service refuses the rest by name.
    """

    rows: list[dict[str, Any]]
    sku: str
    #: Remove a directly-assigned licence that Graph names as conflicting, in
    #: the same call. Never removes one inherited from a group - no user-level
    #: call can - and never one Graph did not name.
    replace_conflicting: bool = False


class LicenseGroupMoveRequest(DryRunnable):
    """Preview rows whose licence is delivered by a dynamic group.

    No licence is named: the write is the attribute the group's membership rule
    reads, and the preview already resolved which attribute and value that is.
    """

    rows: list[dict[str, Any]]


class SyncHealRequest(DryRunnable):
    """One repair, and the scan rows it was chosen from.

    The rows are sent back rather than just their ids because the heal is
    validated against what the operator was looking at — an action a row does
    not offer is refused in `validate_heal_request` rather than attempted.
    """

    action: str
    rows: list[dict[str, Any]] = Field(default_factory=list)


class CloudRemediationRequest(DryRunnable):
    actions: list[dict[str, Any]]


class DeletedObjectRemovalRequest(DryRunnable):
    object_id: str


class StudentPilotMigrationRequest(DryRunnable):
    distinguished_name: str
    run_adsync: bool = False


class StudentPilotBatchMigrationRequest(DryRunnable):
    distinguished_names: list[str] = Field(default_factory=list)
    run_adsync: bool = False
    #: Skip accounts that were never sent the advance notice.
    require_notice: bool = True


class PilotMigrationNoticeRequest(DryRunnable):
    distinguished_names: list[str] = Field(default_factory=list)
    #: Free text printed in the message ("Monday, January 5"); optional.
    effective_date: str = ""
    note: str = ""


class UserPlanCreateRequest(BaseModel):
    user_type: str = "student"
    given_name: str
    surname: str
    student_id: str
    ucid: str = ""
    mail_override: str = ""
    student_identity_pilot: bool | None = None


class UserCreateRequest(DryRunnable):
    """A manual single-account create.

    `password` overrides the generated `{ID}@{FInitial}{LInitial}` for this one
    create. It is the only way to make an account whose ID contains its own name
    — AD refuses such a password however long it is. Passed straight through,
    never returned, never written to the job.
    """

    planned_row: dict[str, Any]
    run_adsync: bool = False
    assign_license: bool = False
    password: str = ""


class JobAdsyncRequest(BaseModel):
    """What a staged live import learned about the sync it ran.

    Deliberately a fixed set of scalars rather than a passthrough of whatever
    the client assembled: this lands in a job report that outlives the session,
    and a report field is a contract. The client drives the wait itself so it can
    show progress, which is why the server cannot record this on its own.
    """

    status: str = ""
    policy_type: str = ""
    target_host: str = ""
    message: str = ""
    attempts: int = 0
    total_waited_seconds: float = 0.0
    wait_status: str = ""
    wait_message: str = ""
    last_successful_sync: str = ""


class AssignLicensesRequest(BaseModel):
    sync_completed: bool = False
    sync_wait: dict[str, Any] | None = None
    # Return at once and assign in a server thread; follow job.licensing.
    background: bool = False


class AdRecycleSearchRequest(BaseModel):
    query: str
    mode: str = "query"


class AdRecycleRestoreRequest(DryRunnable):
    accounts: list[dict[str, Any]] = Field(default_factory=list)


class NameLookupRequest(BaseModel):
    names_text: str
    search_base: str = ""
    use_scan_cache: bool = True


class SsoDispatchRequest(DryRunnable):
    """Email the student SSO handout to a chosen set of accounts.

    `accounts` carries whatever the calling screen already knows — a DN from the
    directory, a cloud id, a job row's `finaid` — and each entry may name its own
    `to_address`. The service re-reads AD for anything it can, so an incomplete
    entry is not a problem; an entry with nothing identifying in it is.
    """

    accounts: list[dict[str, Any]]
    address_mode: str = ADDRESS_CAMPUS
    #: Fallback destination for `address_mode="custom"` — one address for the
    #: whole run, which is how "send this batch to the advisor" is expressed.
    to_address: str = ""
    #: Use the create-time wording (temporary password formula). Only true when
    #: the operator says the account really is new.
    new_account: bool = False
    note: str = ""
    #: Attach the PDF as well. The body now carries the whole handout, so a
    #: Help Desk resend to a phone can go without one.
    attach_pdf: bool = True


class AdSyncWaitRequest(BaseModel):
    baseline_success_time: str = ""
    baseline_snapshot: dict[str, Any] | None = None
    timeout_seconds: float | None = None


@router.get("/livez")
def livez(request: Request) -> dict[str, str]:
    """Minimal anonymous liveness probe. Returns no application data.

    `boot_id` is a random value regenerated on every process start. It carries
    no information about the host, the build or how long it has been up — it
    exists so a restart poller can tell "the server is answering again" from
    "the server never went away", without needing a session that a restart has
    just invalidated.
    """
    return {
        "status": "ok",
        "boot_id": str(getattr(request.app.state, "boot_id", "")),
    }


@router.get("/health")
def health(request: Request) -> dict[str, str | float]:
    return {
        "status": "ok",
        "started_at": float(getattr(request.app.state, "started_at", 0.0)),
    }


@router.get("/health/dependencies")
def health_dependencies() -> dict[str, Any]:
    """Authenticated dependency health: LDAP, AD sync, cloud, and storage."""
    config = load_yaml_config(project_root() / "config.yaml")
    checks: dict[str, Any] = {}

    def _check(name: str, probe) -> None:
        try:
            checks[name] = {"status": "ok", **(probe() or {})}
        except Exception as exc:
            checks[name] = {"status": "error", "detail": str(exc)}

    _check("ldap", lambda: {"detail": get_service().test_connection()})
    _check("adsync", lambda: {"detail": get_service().get_adsync_status()})

    audit_dir = project_root() / config["paths"]["audit"]
    _check(
        "storage",
        lambda: {
            "path": str(audit_dir),
            "writable": os.access(audit_dir, os.W_OK),
            "free_bytes": shutil.disk_usage(audit_dir).free,
        },
    )

    try:
        posture = tls_posture(build_ad_config(config))
        checks["ldap_tls"] = {
            # "disabled" like auth: not broken, but not the posture to run in.
            "status": "error" if posture["problems"] else ("ok" if posture["verified"] else "disabled"),
            **posture,
        }
    except Exception as exc:
        checks["ldap_tls"] = {"status": "error", "detail": str(exc)}

    security = runtime.security_config()
    checks["auth"] = {
        "status": "ok" if security.auth.enabled else "disabled",
        "provider": "entra-oidc",
        "active_sessions": session_store.active_count(),
    }
    overall = "ok" if all(item.get("status") != "error" for item in checks.values()) else "degraded"
    return {"status": overall, "checks": checks}


@router.get("/server/status")
def get_server_status() -> dict[str, Any]:
    import os

    config = load_yaml_config(project_root() / "config.yaml")
    status = server_status(config)
    status["process_pid"] = os.getpid()
    return status


@router.get("/server/update")
def server_update_status() -> dict[str, Any]:
    """What an update would do. Fetches, but changes nothing else."""
    try:
        return server_update.update_status().to_dict()
    except server_update.UpdateError as exc:
        # A status call that cannot reach the remote is information, not a
        # failure — the panel should say so rather than render an error.
        return {**server_update.UpdateStatus().to_dict(), "blocked_reason": str(exc)}


def _refuse_while_jobs_run(force: bool, verb: str) -> None:
    """409 while background work is running, unless the operator said to go ahead.

    Background jobs are threads inside this process; a restart ends them
    mid-row. That used to happen silently, from a button any admin could press
    while another operator's import was writing to AD. The interrupted jobs are
    still closed out honestly at the next startup — this is about not doing it
    by accident.
    """
    if force:
        return
    audit = _get_audit()
    running = audit.running_job_ids()
    if not running:
        return
    described = []
    for job_id in running[:5]:
        meta = audit.load_job_meta(job_id) or {}
        summary = meta.get("summary") or {}
        progress = f", {summary['PROGRESS_PHASE']}" if summary.get("PROGRESS_PHASE") else ""
        if summary.get("PROGRESS_TOTAL"):
            progress = f", {summary.get('PROGRESS_DONE', 0)}/{summary.get('PROGRESS_TOTAL')} rows"
        described.append(f"{meta.get('run_type', 'job')} {job_id[:8]}{progress}")
    more = f" and {len(running) - 5} more" if len(running) > 5 else ""
    raise HTTPException(
        status_code=409,
        detail=(
            f"{len(running)} job(s) are still running ({'; '.join(described)}{more}). "
            f"A {verb} would stop them part-way. Wait for them to finish, or {verb} "
            "anyway — they will be marked interrupted, with every row they finished kept."
        ),
    )


@router.post("/server/update")
def server_update_apply(
    request: Request, force: bool = Query(default=False)
) -> dict[str, Any]:
    """Pull the latest code and restart into it.

    The two are one endpoint because doing the first without the second leaves
    the process running code that is no longer on disk — which reads as "the
    update did nothing" and invites a second click.
    """
    _refuse_while_jobs_run(force, "update")
    supervision = detect_supervision()
    if not supervision.can_restart:
        # Refuse before touching the working tree: updating code we cannot then
        # restart into is worse than not updating at all.
        raise HTTPException(
            status_code=409,
            detail=(
                f"{supervision.detail} Code was not changed — an update that "
                "cannot be restarted into would leave this process running "
                "something other than what is on disk."
            ),
        )

    try:
        result = server_update.apply_update()
    except server_update.UpdateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if not result.get("updated"):
        return {**result, "restarting": False, "supervision": supervision.to_dict()}

    config = load_yaml_config(project_root() / "config.yaml")
    try:
        if supervision.mode == MODE_BARE:
            restart = schedule_server_restart(config)
        else:
            restart = request_supervisor_restart(supervision)
    except (OSError, ValueError) as exc:
        # The code is already updated; say so plainly rather than implying the
        # whole operation failed and inviting a retry that would find nothing
        # left to do.
        raise HTTPException(
            status_code=500,
            detail=(
                f"Code updated to {result.get('current_sha')}, but the restart "
                f"could not be scheduled: {exc}. Restart the service on the host."
            ),
        ) from exc

    return {
        **result,
        "restarting": True,
        "previous_boot_id": str(getattr(request.app.state, "boot_id", "")),
        "supervision": supervision.to_dict(),
        "restart": restart,
    }


@router.post("/server/restart")
def restart_server(
    request: Request, force: bool = Query(default=False)
) -> dict[str, Any]:
    """Restart Warden through whatever supervises it.

    Under a service manager this asks the manager and returns; it must never
    stop the process itself. Doing so makes the manager's own restart-on-failure
    fire at the same time as ours, and the two race for the port.
    """
    config = load_yaml_config(project_root() / "config.yaml")
    supervision = detect_supervision()
    common = {
        "previous_boot_id": str(getattr(request.app.state, "boot_id", "")),
        "supervision": supervision.to_dict(),
    }

    if not supervision.can_restart:
        # A refusal that names the supported command beats scheduling something
        # that cannot work and reporting success.
        raise HTTPException(status_code=409, detail=supervision.detail)
    _refuse_while_jobs_run(force, "restart")

    try:
        if supervision.mode == MODE_BARE:
            info = schedule_server_restart(config)
        else:
            info = request_supervisor_restart(supervision)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=f"Could not schedule restart: {exc}") from exc
    return {"status": "restarting", **common, **info}


@router.get("/server/supervision")
def get_supervision() -> dict[str, Any]:
    """How this process is supervised, and whether the UI may offer a restart."""
    return detect_supervision().to_dict()


@router.get("/config")
def get_config() -> dict[str, Any]:
    return get_service().get_config_summary()


@router.get("/config/settings")
def get_config_settings() -> dict[str, Any]:
    return {
        "settings": get_service().get_settings_form(),
        "editable_paths": sorted(EDITABLE_PATHS),
    }


@router.put("/config/settings")
def update_config_settings(request: SettingsUpdateRequest) -> dict[str, Any]:
    try:
        return get_service().update_settings(request.updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class PreferenceUpdateRequest(BaseModel):
    """Preferences to merge. A null value clears one back to the install default."""

    updates: dict[str, Any]


def _preference_owner() -> str:
    """Whose preferences this request reads and writes: always the caller's.

    There is deliberately no endpoint that takes an object id. Reading someone
    else's theme is harmless; reading their operational defaults is a small
    disclosure, and an endpoint that can name a subject is the shape that grows
    a "just for admins" exception later. The caller's own id is not a parameter.
    """
    operator = current_operator()
    if operator is None:  # pragma: no cover - middleware denies first
        raise HTTPException(status_code=401, detail="Authentication required.")
    return operator.object_id


@router.get("/preferences/me")
def get_my_preferences() -> dict[str, Any]:
    config = load_yaml_config(project_root() / "config.yaml")
    object_id = _preference_owner()
    return {
        # What is actually stored — the UI needs this to tell "I chose the same
        # value the install uses" from "I have not chosen".
        "preferences": load_preferences(object_id),
        "effective": effective_settings(object_id, config),
        "global_defaults": global_defaults(config),
        "preference_paths": sorted(PREFERENCE_PATHS),
        "operational_paths": sorted(OPERATIONAL_PATHS),
    }


@router.put("/preferences/me")
def update_my_preferences(request: PreferenceUpdateRequest) -> dict[str, Any]:
    object_id = _preference_owner()
    try:
        stored = save_preferences(object_id, request.updates)
    except PreferenceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    config = load_yaml_config(project_root() / "config.yaml")
    return {
        "preferences": stored,
        "effective": effective_settings(object_id, config),
        "global_defaults": global_defaults(config),
    }


@router.get("/ad/users/directory/export")
def export_ad_directory(
    q: str = Query(default=""),
    status: str = Query(default="all"),
    user_type: str = Query(default="all"),
    ou: str = Query(default=""),
    stale_days: int | None = Query(default=None, ge=0),
    missing: str = Query(default=""),
    ids: str = Query(default=""),
    sort: str = Query(default="display_name"),
    order: str = Query(default="asc"),
    include_non_person: bool = Query(default=False),
    include_excluded_ous: bool = Query(default=False),
    layout: str = Query(default=""),
) -> StreamingResponse:
    """The filtered directory as CSV — every match, not the page on screen.

    Takes the browse filters and none of its paging. No `refresh`: an export
    reads the cached scan the grid is showing, so the file and the screen agree.

    `layout=student` or `layout=staff` writes the importer's own column names
    instead of the grid's, so the file can be filled in and handed back to
    Import → Preview rather than re-shaped by hand first.
    """
    if layout and layout not in IMPORT_LAYOUTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown export layout '{layout}'. Use " + " or ".join(sorted(IMPORT_LAYOUTS)) + ".",
        )
    if layout and user_type not in IMPORT_LAYOUTS:
        # The importer detects student vs staff from the header row and refuses a
        # file carrying both, so an export in one layout has to be an export of
        # accounts of that one type. Saying so here beats handing over a file
        # that Preview will reject.
        raise HTTPException(
            status_code=400,
            detail=(
                "An import-shaped export needs the Type filter set to student or staff — "
                "the importer reads one layout per file and rejects a mixed batch."
            ),
        )
    if layout and layout != user_type:
        raise HTTPException(
            status_code=400,
            detail=f"Type is filtered to {user_type}, so the export layout must be {user_type}.",
        )
    service = get_directory_service()
    filters = build_directory_filters(
        q=q,
        status=status,
        user_type=user_type,
        ou=ou,
        stale_days=stale_days,
        missing=missing,
        ids=[value for value in ids.split(",") if value.strip()],
    )
    csv_text = service.export_csv(
        filters=filters,
        sort=sort,
        order=order,
        include_non_person=include_non_person,
        include_excluded_ous=include_excluded_ous,
        layout=layout,
    )
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    name = f"warden-{layout}-import-{stamp}.csv" if layout else f"warden-directory-{stamp}.csv"
    return StreamingResponse(
        io.BytesIO(csv_text.encode("utf-8-sig")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/ad/users/directory")
async def list_ad_directory(
    q: str = Query(default=""),
    status: str = Query(default="all"),
    user_type: str = Query(default="all"),
    ou: str = Query(default=""),
    stale_days: int | None = Query(default=None, ge=0),
    missing: str = Query(default=""),
    # A pasted list of campus IDs, comma-separated. When present the grid shows
    # exactly those accounts, so a list out of an email can be worked with the
    # same selection, actions and export as any other view.
    ids: str = Query(default="", max_length=8000),
    sort: str = Query(default="display_name"),
    order: str = Query(default="asc"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    include_non_person: bool = Query(default=False),
    include_excluded_ous: bool = Query(default=False),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """Read-only directory browse (docs/FUTURE-USERS-DIRECTORY.md)."""
    service = get_directory_service()
    filters = build_directory_filters(
        q=q,
        status=status,
        user_type=user_type,
        ou=ou,
        stale_days=stale_days,
        missing=missing,
        ids=[value for value in ids.split(",") if value.strip()],
    )
    try:
        return await asyncio.to_thread(
            service.list_users,
            filters=filters,
            sort=sort,
            order=order,
            offset=offset,
            limit=limit,
            include_non_person=include_non_person,
            include_excluded_ous=include_excluded_ous,
            refresh=refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/snapshot")
async def snapshot_status() -> dict[str, Any]:
    """Age and contents of the stored snapshot, or nulls if none has been taken."""
    snapshot = await asyncio.to_thread(get_snapshot_service().current)
    return {"snapshot": snapshot.status() if snapshot else None}


@router.post("/snapshot/refresh")
async def refresh_snapshot(request: SnapshotRefreshRequest) -> dict[str, Any]:
    """Re-fetch AD and M365 and replace the stored snapshot."""
    try:
        snapshot = await asyncio.to_thread(
            get_snapshot_service().refresh,
            search_base=request.search_base or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"snapshot": snapshot.status()}


@router.get("/ad/users/duplicate-ids")
async def list_duplicate_campus_ids(
    refresh: bool = Query(default=False),
    search_base: str = Query(default=""),
) -> dict[str, Any]:
    """Every campus ID in the domain carried by more than one account."""
    service = get_directory_service()
    try:
        return await asyncio.to_thread(
            service.duplicate_ids,
            refresh=refresh,
            search_base=search_base or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/ad/users/search")
async def search_ad_users(
    q: str = Query(..., min_length=1),
    limit: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    try:
        matches = await asyncio.to_thread(get_user_editor_service().search_users, q, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"matches": matches, "count": len(matches)}


@router.get("/directory/find")
async def find_directory_users(
    q: str = Query(..., min_length=1),
    limit: int = Query(default=25, ge=1, le=100),
    include_excluded_ous: bool = Query(default=False),
) -> dict[str, Any]:
    """Look one person up in the snapshot — no LDAP bind, no Graph call.

    The lookup this exists for runs on every keystroke, so it must not be able
    to reach the network. When there is no snapshot it says so (`snapshot:
    null`) rather than quietly falling back to the slow path: whether to search
    live or take a snapshot is the operator's call, and one of them costs a
    two-directory fetch.
    """
    result = await asyncio.to_thread(
        get_directory_service().find_users,
        q,
        limit=limit,
        include_excluded_ous=include_excluded_ous,
    )
    return result


@router.get("/ad/users/detail")
async def get_ad_user_detail(
    dn: str | None = Query(default=None),
    cloud_id: str | None = Query(default=None),
) -> dict[str, Any]:
    try:
        if cloud_id:
            return await asyncio.to_thread(get_user_editor_service().get_cloud_user, cloud_id=cloud_id)
        if dn:
            return await asyncio.to_thread(get_user_editor_service().get_user, dn)
        raise ValueError("Provide dn or cloud_id")
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.put("/ad/users/edit")
async def edit_ad_user(request: UserEditRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().edit_user,
            request.distinguished_name,
            request.updates,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/fill-ucid")
async def fill_ucid_from_banner(request: UcidFillRequest) -> dict[str, Any]:
    """Fill extensionAttribute9 from Banner for accounts that have none.

    A write to AD sourced from Banner, so it sits behind the same gates as any
    other attribute edit: `user.update`, and `write.execute` to leave dry run.
    """
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().fill_ucids_from_banner,
            request.distinguished_names,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/heal-proxies")
async def heal_ad_user_proxies(request: UserHealRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().heal_proxies,
            request.distinguished_name,
            dry_run=request.dry_run,
            keep_aliases=request.keep_aliases,
            run_adsync=request.run_adsync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/bulk-heal-proxies")
async def bulk_heal_ad_user_proxies(request: UserBulkHealRequest) -> dict[str, Any]:
    """Proxy heal across a directory selection (docs/FUTURE-USERS-DIRECTORY.md)."""
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().bulk_heal_proxies,
            request.distinguished_names,
            dry_run=request.dry_run,
            run_adsync=request.run_adsync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/rename")
async def rename_ad_user(request: UserRenameRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().rename_user,
            request.distinguished_name,
            given_name=request.given_name,
            surname=request.surname,
            dry_run=request.dry_run,
            heal_proxies=request.heal_proxies,
            keep_aliases=request.keep_aliases,
            run_adsync=request.run_adsync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/reset-password")
async def reset_ad_user_password(request: UserPasswordResetRequest) -> dict[str, Any]:
    """Set a new password on one account — the standard formula, or a typed one."""
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().reset_password,
            request.distinguished_name,
            dry_run=request.dry_run,
            mode=request.mode,
            new_password=request.new_password,
            force_change=request.force_change,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/cloud-check")
async def cloud_check_ad_user(request: UserCloudCheckRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            get_user_editor_service().cloud_check,
            request.distinguished_name,
            cloud_id=request.cloud_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/ad/users/auth-phone")
async def get_auth_phone(distinguished_name: str = "", cloud_id: str = "") -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            get_user_editor_service().get_auth_phone,
            distinguished_name,
            cloud_id=cloud_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ad/users/auth-phone")
async def set_auth_phone(request: UserAuthPhoneRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().set_auth_phone,
            request.distinguished_name,
            cloud_id=request.cloud_id,
            phone_number=request.phone_number,
            phone_type=request.phone_type,
            dry_run=request.dry_run,
            acknowledge_risk=request.acknowledge_risk,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/fix-cloud-alias")
async def fix_cloud_alias(request: UserCloudFixRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().fix_cloud_alias,
            request.distinguished_name,
            dry_run=request.dry_run,
            cloud_id=request.cloud_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/diagnose-sync")
async def diagnose_sync(request: UserCloudCheckRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            get_user_editor_service().diagnose_sync,
            request.distinguished_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ad/users/link-sync-anchor")
async def link_sync_anchor(request: UserCloudFixRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().link_sync_anchor,
            request.distinguished_name,
            dry_run=request.dry_run,
            cloud_id=request.cloud_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/remove-deleted-object")
async def remove_deleted_object(request: DeletedObjectRemovalRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().remove_deleted_object,
            request.object_id,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/notifications/sso-document")
async def send_sso_document(request: SsoDispatchRequest) -> dict[str, Any]:
    """Email the student SSO handout on demand — one account or a selection."""
    try:
        job = await asyncio.to_thread(
            get_sso_dispatch_service().dispatch,
            request.accounts,
            address_mode=request.address_mode,
            to_address=request.to_address,
            new_account=request.new_account,
            note=request.note,
            attach_pdf=request.attach_pdf,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/migrate-student-pilot")
async def migrate_student_pilot(request: StudentPilotMigrationRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_student_pilot_migration_service().migrate,
            request.distinguished_name,
            dry_run=request.dry_run,
            run_adsync=request.run_adsync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/migrate-student-pilot/batch")
async def migrate_student_pilot_batch(request: StudentPilotBatchMigrationRequest) -> dict[str, Any]:
    """Move a directory selection to @students.mvsu.edu as one job."""
    try:
        job = await asyncio.to_thread(
            get_student_pilot_migration_service().migrate_batch,
            request.distinguished_names,
            dry_run=request.dry_run,
            run_adsync=request.run_adsync,
            require_notice=request.require_notice,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/jobs/{job_id}/verify-pilot-migration")
async def verify_pilot_migration(job_id: str) -> dict[str, Any]:
    """Read each migrated account in Entra: new sign-in synced, licenses still held."""
    try:
        job = await asyncio.to_thread(get_student_pilot_migration_service().verify_job, job_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


class PilotAliasFixRequest(DryRunnable):
    """No rows: the mailboxes and the alias to add come from the job's own Verify results."""


@router.post("/jobs/{job_id}/fix-pilot-aliases")
async def fix_pilot_aliases(job_id: str, request: PilotAliasFixRequest) -> dict[str, Any]:
    """Add the new onmicrosoft alias to migrated mailboxes Verify found without one. Add-only."""
    try:
        job, alias_fix = await asyncio.to_thread(
            get_student_pilot_migration_service().fix_cloud_aliases, job_id, dry_run=request.dry_run
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {**_job_response(job), "alias_fix": alias_fix}


@router.post("/notifications/pilot-migration-notice")
async def send_pilot_migration_notice(request: PilotMigrationNoticeRequest) -> dict[str, Any]:
    """Email each selected student their new address before the switch."""
    try:
        job = await asyncio.to_thread(
            get_pilot_notice_service().send,
            request.distinguished_names,
            effective_date=request.effective_date,
            note=request.note,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.get("/ad/users/create-template")
async def get_ad_user_create_template(
    dn: str = Query(default=""),
    cloud_id: str = Query(default=""),
) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            get_user_editor_service().get_create_template,
            user_dn=dn,
            cloud_id=cloud_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ad/users/plan-create")
async def plan_ad_user_create(request: UserPlanCreateRequest) -> dict[str, Any]:
    try:
        result = await asyncio.to_thread(
            get_user_editor_service().plan_manual_create,
            user_type=request.user_type,
            given_name=request.given_name,
            surname=request.surname,
            student_id=request.student_id,
            ucid=request.ucid,
            mail_override=request.mail_override,
            student_identity_pilot=request.student_identity_pilot,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return result


@router.post("/ad/users/create")
async def create_ad_user(request: UserCreateRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_user_editor_service().create_manual_user,
            planned_row=request.planned_row,
            dry_run=request.dry_run,
            run_adsync=request.run_adsync,
            assign_license=request.assign_license,
            password=request.password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    response = _job_response(job)
    if job.licensing:
        response["licensing"] = job.licensing
    return response


@router.get("/ad/test-connection")
def test_connection() -> dict[str, Any]:
    try:
        return get_service().test_connection()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/ad/discover")
def discover() -> dict[str, Any]:
    try:
        return get_service().discover()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/ad/sync/status")
def adsync_status() -> dict[str, Any]:
    try:
        return get_service().get_adsync_status()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ad/sync")
def adsync_run(
    policy_type: SyncPolicyType = Query(default=SyncPolicyType.DELTA),
    wait_for_completion: bool = Query(default=False),
    record_job: bool = Query(default=True),
) -> dict[str, Any]:
    service = get_service()
    try:
        pre_status = service.get_adsync_status()
        baseline_snapshot = service.scheduler_snapshot(pre_status)
        baseline = str(baseline_snapshot.get("last_success") or "").strip()
        result = service.run_adsync(policy_type)
        result["baseline_success_time"] = baseline
        result["baseline_snapshot"] = baseline_snapshot
        if wait_for_completion and result.get("status") in {"started", "already_running"}:
            result["wait"] = service.wait_for_adsync_cycle_complete(
                baseline_success_time=baseline,
                baseline_snapshot=baseline_snapshot,
            )
        if record_job:
            job = service.log_adsync_job(result)
            job_meta = _job_response(job, include_rows=False)
            result.update(
                {
                    "job_id": job.job_id,
                    "created_at": job.created_at,
                    "run_type": job.run_type,
                    "dry_run": job.dry_run,
                    "summary": job.summary,
                    "report_urls": job_meta["report_urls"],
                }
            )
        return result
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/licensing/skus")
async def list_licensing_skus() -> dict[str, Any]:
    """The tenant's subscriptions, with seats left, for the roster picker."""
    try:
        return await asyncio.to_thread(get_license_service().list_skus)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/licensing/dynamic-groups")
async def list_licensing_dynamic_groups() -> dict[str, Any]:
    """Licence-carrying dynamic groups and the attribute each rule reads."""
    try:
        return await asyncio.to_thread(get_license_service().list_dynamic_groups)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/licensing/roster/preview")
async def preview_license_roster(
    sku: str = Query(..., description="SKU id, part number, or friendly name"),
    file: UploadFile | None = File(default=None),
    roster_text: str = Form(default=""),
) -> dict[str, Any]:
    """Resolve a roster of campus IDs and say what licensing them would do.

    Takes a file or pasted text, because the same list arrives both ways: a
    spreadsheet export from a department, or a column copied out of one.
    """
    text = roster_text
    if file is not None:
        raw = await file.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            # Excel on Windows still writes cp1252 for a plain "Save as CSV",
            # and a name with an accent in it would otherwise fail the upload.
            text = raw.decode("cp1252", errors="replace")
    if not text.strip():
        raise HTTPException(status_code=400, detail="Upload a roster file or paste the IDs.")

    try:
        job = await asyncio.to_thread(get_license_service().preview, text, sku=sku)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/licensing/assign")
async def assign_roster_licenses(request: LicenseAssignRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_license_service().assign,
            request.rows,
            sku=request.sku,
            dry_run=request.dry_run,
            replace_conflicting=request.replace_conflicting,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/licensing/group-move")
async def move_license_groups(request: LicenseGroupMoveRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_license_service().move_groups,
            request.rows,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.get("/ad/sync/heal-actions")
def sync_heal_actions() -> dict[str, Any]:
    """The repairs Warden can run, with what each one does.

    Served rather than hard-coded in the UI so a heal cannot appear on screen
    without the explanation the operator is agreeing to.
    """
    return {"actions": list(HEAL_ACTIONS.values())}


@router.post("/ad/sync/health")
async def scan_sync_health(
    refresh: bool = Query(default=False, description="Bypass the Entra user cache for a fresh pull"),
) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(get_sync_health_service().scan, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/sync/heal")
async def heal_sync_errors(request: SyncHealRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_sync_health_service().heal,
            request.action,
            request.rows,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/sync/wait")
async def adsync_wait(request: AdSyncWaitRequest) -> dict[str, Any]:
    service = get_service()
    try:
        return await asyncio.to_thread(
            service.wait_for_adsync_cycle_complete,
            baseline_success_time=request.baseline_success_time,
            baseline_snapshot=request.baseline_snapshot,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ad/audit")
def run_ad_audit(
    search_base: str | None = Query(default=None),
    stale_days: int | None = Query(default=None, ge=30, le=3650),
    refresh: bool = Query(default=False, description="Bypass AD scan and Graph caches for a fresh pull"),
) -> dict[str, Any]:
    try:
        job = get_audit_service().run_audit(
            search_base=search_base,
            stale_days=stale_days,
            refresh=refresh,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)



@router.get("/ad/recycle-bin/status")
async def ad_recycle_bin_status(
    refresh: bool = Query(default=False, description="Bypass cached recycle-bin status probe"),
) -> dict[str, Any]:
    try:
        payload = await asyncio.to_thread(get_ad_recycle_service().get_recycle_bin_status, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return payload


@router.post("/ad/recycle-bin/search")
async def ad_recycle_bin_search(request: AdRecycleSearchRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_ad_recycle_service().search_deleted,
            request.query,
            mode=request.mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/recycle-bin/restore")
async def ad_recycle_bin_restore(request: AdRecycleRestoreRequest) -> dict[str, Any]:
    service = get_ad_recycle_service()
    try:
        if request.dry_run:
            job = await asyncio.to_thread(
                service.restore_accounts,
                request.accounts,
                dry_run=True,
            )
        else:
            job = service.start_background_restore(request.accounts, dry_run=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    include_rows = request.dry_run and len(request.accounts) <= 50
    return _job_response(job, include_rows=include_rows)


@router.post("/ad/audit/recycle-bin")
async def run_ad_recycle_audit(
    refresh: bool = Query(default=False, description="Bypass cached deleted-object scan for a fresh LDAP pull"),
) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(get_ad_recycle_service().run_recycle_audit, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/name-lookup")
async def run_name_lookup(request: NameLookupRequest) -> dict[str, Any]:
    try:
        # Matching may fall back to blocking LDAP lookups — keep it off the event loop.
        job = await asyncio.to_thread(
            get_audit_service().run_name_lookup,
            request.names_text,
            search_base=request.search_base.strip() or None,
            use_scan_cache=request.use_scan_cache,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/audit/cloud-alias")
async def run_cloud_alias_audit(
    refresh: bool = Query(default=False, description="Bypass Graph user-list cache for a fresh tenant scan"),
) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(get_cloud_alias_service().run_audit, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/audit/cloud")
async def run_cloud_audit(
    stale_days: int | None = Query(default=None, ge=30, le=3650),
    refresh: bool = Query(default=False, description="Bypass Graph user-list cache for a fresh tenant scan"),
) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_cloud_audit_service().run_audit,
            stale_days=stale_days,
            refresh=refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/remediate/cloud-alias")
async def remediate_cloud_alias(request: CloudAliasRemediationRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_cloud_alias_service().remediate,
            request.rows,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/compare")
async def compare_source_ad(
    files: list[UploadFile] = File(...),
    search_base: str | None = Query(default=None),
    user_type: str = Query(default="student"),
    refresh: bool = Query(default=False, description="Bypass AD scan cache for a fresh LDAP pull"),
) -> dict[str, Any]:
    all_rows = []
    source_files: list[str] = []
    parse_issues = []

    for upload in files:
        rows, issues, source_name = await _read_and_parse_csv(upload, user_type=user_type)
        source_files.append(source_name)
        all_rows.extend(rows)
        parse_issues.extend([issue.__dict__ for issue in issues])

    if parse_issues:
        raise HTTPException(status_code=400, detail={"issues": parse_issues})

    # Compare plans against a single user_type — reject mixed-format uploads
    # instead of silently comparing staff rows as students (or vice versa).
    batch_formats = summarize_batch_formats(all_rows)
    if len(batch_formats) > 1:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "MIXED_BATCH",
                "message": (
                    "Compare mixes student and staff CSV formats in one upload. "
                    "Compare one format at a time."
                ),
                "files": batch_formats,
            },
        )

    try:
        # LDAP scan is blocking — keep it off the event loop.
        job = await asyncio.to_thread(
            get_audit_service().run_compare,
            all_rows,
            source_files=source_files,
            search_base=search_base,
            user_type=user_type,
            refresh=refresh,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/remediate")
def remediate_ad(request: RemediationRequest) -> dict[str, Any]:
    try:
        job = get_remediation_service().execute(
            request.actions,
            dry_run=request.dry_run,
            target_ou=request.target_ou,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/enable")
async def enable_ad_accounts(request: AccountEnableRequest) -> dict[str, Any]:
    """Re-enable AD accounts, optionally moving them to a chosen OU."""
    try:
        job = await asyncio.to_thread(
            get_remediation_service().enable_accounts,
            request.accounts,
            dry_run=request.dry_run,
            target_ou=request.target_ou,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/enable-cloud")
async def enable_cloud_accounts(request: CloudRemediationRequest) -> dict[str, Any]:
    """Set accountEnabled = true on Entra accounts that are disabled, not deleted."""
    try:
        job = await asyncio.to_thread(
            get_cloud_remediation_service().enable_accounts,
            request.actions,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/users/delete")
async def delete_ad_accounts(request: AccountDeleteRequest) -> dict[str, Any]:
    """Delete AD user objects. Separate from /ad/remediate because it cannot be undone."""
    try:
        job = await asyncio.to_thread(
            get_remediation_service().delete_accounts,
            request.accounts,
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/ad/remediate/cloud")
async def remediate_cloud(request: CloudRemediationRequest) -> dict[str, Any]:
    service = get_cloud_remediation_service()
    try:
        if request.dry_run:
            job = await asyncio.to_thread(
                service.execute,
                request.actions,
                dry_run=True,
            )
        else:
            job = service.start_background(request.actions, dry_run=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    include_rows = request.dry_run and len(request.actions) <= 50
    return _job_response(job, include_rows=include_rows)


@router.get("/ad/remediate/cloud/status")
async def cloud_remediation_status() -> dict[str, Any]:
    active = get_cloud_remediation_service().active_job_id()
    if not active:
        return {"running": False, "job_id": ""}
    meta = _get_audit().load_job_meta(active)
    return {
        "running": True,
        "job_id": active,
        "summary": (meta or {}).get("summary", {}),
    }


@router.post("/upload")
async def upload_csv(
    files: list[UploadFile] = File(...),
    user_type: str = Query(default="student"),
) -> dict[str, Any]:
    all_rows = []
    all_issues = []
    source_files: list[str] = []

    for upload in files:
        rows, issues, source_name = await _read_and_parse_csv(upload, user_type=user_type)
        source_files.append(source_name)
        all_rows.extend(rows)
        all_issues.extend([issue.__dict__ for issue in issues])

    batch_formats = summarize_batch_formats(all_rows)
    return {
        "source_files": source_files,
        "row_count": len(all_rows),
        "csv_format": all_rows[0].csv_format if all_rows else None,
        "batch_formats": batch_formats,
        "mixed_batch": len(batch_formats) > 1,
        "rows": [
            {
                "source_file": row.source_file,
                "line_number": row.line_number,
                "student_id": row.student_id,
                "fname": row.fname,
                "lname": row.lname,
                "ucid": row.ucid,
                "school_email": row.school_email,
                "csv_format": row.csv_format,
            }
            for row in all_rows
        ],
        "issues": all_issues,
    }


@router.post("/preview")
async def preview(
    files: list[UploadFile] = File(...),
    user_type: str = Query(default="student"),
    suffix_strategy: SuffixStrategy = Query(default=SuffixStrategy.NUMERIC),
    target_ou: str | None = Query(default=None),
    batch_mode: str | None = Query(default=None, description="strict | mixed (default from config)"),
    student_identity_pilot: bool | None = Query(default=None),
) -> dict[str, Any]:
    all_rows = []
    parse_issues = []
    source_files: list[str] = []

    for upload in files:
        rows, issues, source_name = await _read_and_parse_csv(upload, user_type=user_type)
        source_files.append(source_name)
        all_rows.extend(rows)
        parse_issues.extend([issue.__dict__ for issue in issues])

    def _run_preview():
        service = get_service()
        planned, dedupe_issues = service.preview_rows(
            all_rows,
            user_type=user_type,
            suffix_strategy=suffix_strategy,
            target_ou_override=target_ou,
            batch_mode=batch_mode,
            student_identity_pilot=student_identity_pilot,
        )
        effective_mode = service.resolve_batch_mode(batch_mode)
        batch_summary = service.build_batch_summary(all_rows, batch_mode=effective_mode)
        if batch_summary["mixed_batch"]:
            # Each row carries its own target_ou; a single job-level OU would lie.
            resolved_ou = "mixed"
        else:
            effective_type = user_type
            if effective_mode == "mixed" and all_rows:
                effective_type = all_rows[0].csv_format
            resolved_ou = service.resolve_target_ou(effective_type, target_ou)
        all_issues = [*parse_issues, *dedupe_issues]
        job = service.save_preview_report(
            planned_rows=planned,
            issues=all_issues,
            source_files=source_files,
            target_ou=resolved_ou,
        )
        return planned, resolved_ou, job, batch_summary

    try:
        # Per-row LDAP lookups are blocking — keep them off the event loop.
        planned, resolved_ou, job, batch_summary = await asyncio.to_thread(_run_preview)
    except MixedBatchError as exc:
        raise _mixed_batch_http_error(exc) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    response = _job_response(job)
    response["planned_rows"] = planned
    response["target_ou"] = resolved_ou
    response["batch_summary"] = batch_summary
    response["duplicate_ids"] = summarize_duplicate_ids(planned)
    return response


@router.post("/preview/paste-list")
async def preview_paste_list(request: PasteListPreviewRequest) -> dict[str, Any]:
    def _run_preview():
        service = get_service()
        planned, all_issues = service.preview_paste_list(
            request.names_text,
            user_type=request.user_type,
            suffix_strategy=request.suffix_strategy,
            target_ou_override=request.target_ou or None,
            student_identity_pilot=request.student_identity_pilot,
        )
        resolved_ou = service.resolve_target_ou(request.user_type, request.target_ou or None)
        job = service.save_preview_report(
            planned_rows=planned,
            issues=all_issues,
            source_files=["paste_list"],
            target_ou=resolved_ou,
        )
        return planned, resolved_ou, job

    try:
        planned, resolved_ou, job = await asyncio.to_thread(_run_preview)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    response = _job_response(job)
    response["planned_rows"] = planned
    response["target_ou"] = resolved_ou
    response["duplicate_ids"] = summarize_duplicate_ids(planned)
    response["input_mode"] = "paste_list"
    return response


def _run_import_pipeline(
    service: Any,
    planned_users: list[Any],
    request: "ImportRequest",
    *,
    job: Any = None,
    background: bool = False,
) -> dict[str, Any]:
    """The whole of an import run: rows, then Banner, AD Connect and licensing.

    Synchronous, so the same code serves a request that waits for it and a
    background thread that does not. `background` leaves the job marked
    running until the last step is done, then the caller closes it.
    """
    job = service.execute_import(
        planned_users,
        source_files=request.source_files,
        dry_run=request.dry_run,
        student_identity_pilot=request.student_identity_pilot,
        job=job,
        keep_running=background,
    )

    # Before the sync, deliberately. Banner needs nothing from Entra, an AD
    # Connect cycle takes minutes and can fail, and the whole point of doing
    # this here is that the addresses reach the system of record without
    # depending on anything downstream of them.
    banner_result = None
    if should_post_banner_on_import(
        dry_run=request.dry_run,
        post_banner=request.post_banner,
        auto_post_after_import=bool(
            for_current_operator("banner.auto_post_after_import", service.config)
        ),
    ):
        operator = current_operator()
        if operator is not None and not operator.has(USER_UPDATE):
            # Import and user.update are separate grants. Someone who may create
            # accounts but not change them does not get to write the SIS as a
            # side effect of an import.
            banner_result = {
                "status": "skipped",
                "reason": f"Posting to Banner needs the {USER_UPDATE} permission.",
            }
        else:
            banner_result = BannerEmailService().post_for_job(job)
        if banner_result.get("status") != "skipped":
            job.banner = banner_result
            service.audit.save_job(job)

    adsync_result = None
    should_sync = should_run_adsync_on_import(
        dry_run=request.dry_run,
        run_adsync=request.run_adsync,
        assign_license=request.assign_license,
        # Resolved for this operator, not for the install. Flipping the global
        # used to change what everyone else's next import did, mid-session, with
        # no signal in their browser — the setting most likely to produce a
        # confusing incident while several people are learning the tool.
        auto_sync_after_import=bool(
            for_current_operator("adsync.auto_sync_after_import", service.config)
        ),
    )
    if should_sync:
        try:
            pre_status = service.get_adsync_status()
            baseline_snapshot = service.scheduler_snapshot(pre_status)
            baseline = str(baseline_snapshot.get("last_success") or "").strip()
            adsync_result = service.run_adsync(request.adsync_policy)
            if adsync_result.get("status") in {"started", "already_running"}:
                adsync_result["wait"] = service.wait_for_adsync_cycle_complete(
                    baseline_success_time=baseline,
                    baseline_snapshot=baseline_snapshot,
                )
        except Exception as exc:
            adsync_result = {"status": "failed", "message": str(exc)}

    if adsync_result and not request.dry_run:
        job.adsync = adsync_result
        service.audit.save_job(job)

    license_result = None
    if not request.dry_run and request.assign_license:
        sync_waited = (
            adsync_result is not None
            and adsync_result.get("wait", {}).get("status") == "completed"
        )
        license_result = service.assign_licenses_for_job(
            job,
            after_sync=bool(adsync_result and not sync_waited),
            sync_wait=adsync_result.get("wait") if adsync_result else None,
            require_sync_completed=bool(adsync_result),
        )
        if license_result.get("status") != "skipped":
            job.licensing = license_result
            service.audit.save_job(job)

    response = _job_response(job)
    if license_result:
        response["licensing"] = license_result
    if banner_result:
        response["banner"] = banner_result
    return response


_import_logger = logging.getLogger("warden.import")


def _run_import_in_background(service: Any, job: Any, planned_users: list[Any], request: "ImportRequest") -> None:
    try:
        _run_import_pipeline(service, planned_users, request, job=job, background=True)
        job.summary = {k: v for k, v in (job.summary or {}).items() if not k.startswith("PROGRESS_")}
        service.audit.save_job(job)
    except Exception as exc:
        _import_logger.exception("Background import %s stopped", job.job_id)
        if str((job.summary or {}).get("PROGRESS_STATUS") or "") == "running":
            service.mark_import_failed(job, exc)


@router.post("/import")
async def import_users(request: ImportRequest) -> dict[str, Any]:
    planned_users = dicts_to_planned_users(request.planned_rows)
    service = get_service()

    if request.background:
        # The browser gets the job id now and follows the job, instead of
        # holding one request open for the whole run. A 3,000-row import takes
        # longer than a reverse proxy will wait, and when the proxy gave up the
        # operator saw a failure while the thread kept writing to AD.
        job = service.audit.create_job(
            dry_run=request.dry_run,
            source_files=request.source_files,
            run_type="import",
            target_ou=planned_users[0].target_ou if planned_users else "",
        )
        service.audit.summarize(job)
        job.summary.update({"PROGRESS_STATUS": "running", "PROGRESS_DONE": 0, "PROGRESS_TOTAL": len(planned_users)})
        service.audit.save_job_meta(job)
        # Copied context: the thread acts as this operator (job attribution,
        # the Banner permission check, per-operator preferences).
        context = contextvars.copy_context()
        threading.Thread(
            target=context.run,
            args=(_run_import_in_background, service, job, planned_users, request),
            name=f"import-{job.job_id[:8]}",
            daemon=True,
        ).start()
        return {**_job_response(job, include_rows=False), "background": True}

    try:
        return await asyncio.to_thread(_run_import_pipeline, service, planned_users, request)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/jobs")
def list_jobs(
    request: Request,
    limit: int = Query(default=50, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    run_type: str = Query(default=""),
    mode: str = Query(default=""),
    q: str = Query(default=""),
    exclude_run_types: str = Query(default="", description="Comma-separated run types to leave out"),
) -> Response:
    """One page of the job index, filtered server-side.

    `total` is every retained job; `matched` is how many pass the filters, so a
    client can page through a narrowed list without downloading the rest.
    """
    audit = _get_audit()
    excluded = frozenset(part.strip() for part in exclude_run_types.split(",") if part.strip())
    query_key = hashlib.sha1(
        "\x1f".join([run_type, mode, q, ",".join(sorted(excluded))]).encode("utf-8")
    ).hexdigest()[:12]
    etag = f'W/"{audit.index_mtime():.0f}-{limit}-{offset}-{query_key}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
    jobs, matched = audit.query_jobs(
        limit=limit,
        offset=offset,
        run_type=run_type,
        mode=mode,
        q=q,
        exclude_run_types=excluded,
    )
    return JSONResponse(
        {
            "jobs": jobs,
            "count": len(jobs),
            "total": audit.job_count(),
            "matched": matched,
            "offset": offset,
            "limit": limit,
        },
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )


@router.get("/jobs/stats")
def job_stats() -> dict[str, Any]:
    audit = _get_audit()
    items = audit.list_jobs(limit=0, offset=0)
    by_type: dict[str, int] = {}
    with_issues = 0
    failed = 0
    running: list[str] = []
    last_24h = 0
    last_7d = 0
    now = datetime.now(timezone.utc).timestamp()
    for item in items:
        run_type = str(item.get("run_type") or "unknown")
        by_type[run_type] = by_type.get(run_type, 0) + 1
        if int(item.get("issue_count") or 0) > 0:
            with_issues += 1
        summary = item.get("summary") or {}
        if int(summary.get("FAILED") or 0) > 0:
            failed += 1
        if str(summary.get("PROGRESS_STATUS") or "") == "running":
            running.append(str(item.get("job_id") or ""))
        try:
            created_ts = datetime.fromisoformat(str(item.get("created_at") or "")).timestamp()
        except ValueError:
            continue
        if now - created_ts <= 86400:
            last_24h += 1
        if now - created_ts <= 7 * 86400:
            last_7d += 1
    return {
        "total": len(items),
        "by_type": by_type,
        "with_issues": with_issues,
        "with_failed": failed,
        "running": running,
        "last_24h": last_24h,
        "last_7d": last_7d,
    }


@router.get("/jobs/export")
def export_jobs_index(
    run_type: str = Query(default=""),
    mode: str = Query(default=""),
    q: str = Query(default=""),
) -> StreamingResponse:
    """Export the job index (list of retained jobs) as CSV, honoring list filters."""
    csv_text = _get_audit().export_index_csv(run_type=run_type, mode=mode, q=q)
    return StreamingResponse(
        io.BytesIO(csv_text.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="jobs-index.csv"'},
    )


@router.get("/jobs/{job_id}/banner-candidates")
def get_job_banner_candidates(job_id: str) -> dict[str, Any]:
    """Which of a job's rows describe a student identity that reached AD.

    The rule is not "status == CREATED". A live import also reports `UPDATED`,
    `LINKED` and `READY`, and an account whose address was set by a rename or a
    pilot migration is exactly as much a Banner candidate as one an import made.
    Getting that wrong reads to an operator as "Warden refuses to post accounts
    it created", which is the bug this endpoint exists to stop repeating.

    So the answer comes from `student_email_entries` — the same classification
    behind each job's student-emails roster CSV — rather than from a status list
    written out a second time in the browser, where it would drift.

    A dry run is refused outright: its rows describe accounts that were planned
    and never written, and posting those would invent students in Banner.
    """
    meta = _get_audit().load_job_meta(job_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Job not found.")

    run_type = str(meta.get("run_type") or "")
    dry_run = bool(meta.get("dry_run"))
    payload: dict[str, Any] = {
        "job_id": job_id,
        "run_type": run_type,
        "dry_run": dry_run,
        "eligible": run_type in STUDENT_EMAIL_RUN_TYPES and not dry_run,
        "candidates": [],
    }
    if not payload["eligible"]:
        return payload

    job = _get_audit().load_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if run_type == "user_pilot_migration":
        # Only students Verify has read as VERIFIED: until AD Connect carries the
        # new aliases to Exchange, mail Banner sends to the new address bounces.
        payload["candidates"], payload["held_back"] = migration_banner_candidates(job)
        return payload
    payload["candidates"] = [
        {"student_id": number, "email_address": email}
        for number, email in student_email_entries(job.rows, run_type=run_type)
    ]
    return payload


@router.get("/jobs/{job_id}/rows")
def get_job_rows(
    job_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    status: str = Query(default=""),
    q: str = Query(default=""),
    sort: str = Query(default=""),
    order: str = Query(default="asc"),
) -> dict[str, Any]:
    payload = _get_audit().query_rows(
        job_id,
        offset=offset,
        limit=limit,
        status=status,
        q=q,
        sort=sort,
        order=order,
    )
    if payload is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return payload


@router.get("/jobs/{job_id}/export")
def export_job_rows(
    job_id: str,
    status: str = Query(default=""),
    q: str = Query(default=""),
    sort: str = Query(default=""),
    order: str = Query(default="asc"),
) -> StreamingResponse:
    csv_text = _get_audit().export_rows_csv(
        job_id,
        status=status,
        q=q,
        sort=sort,
        order=order,
    )
    if csv_text is None:
        raise HTTPException(status_code=404, detail="Job not found")
    filename = f"{job_id[:8]}-filtered.csv"
    return StreamingResponse(
        io.BytesIO(csv_text.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/jobs/{job_id}")
def get_job(job_id: str, include_rows: bool = Query(default=True)) -> JSONResponse:
    audit = _get_audit()
    if not include_rows:
        meta = audit.load_job_meta(job_id)
        if meta is None:
            raise HTTPException(status_code=404, detail="Job not found")
        report_keys = list((meta.get("reports") or {}).keys())
        meta["report_urls"] = {
            key: f"/api/jobs/{job_id}/report/{report_route_name(key)}" for key in report_keys
        }
        meta["report_details"] = report_details(report_keys)
        meta.setdefault("artifacts", [])
        meta.setdefault("document_summary", {})
        meta.setdefault("notification_summary", {})
        meta.setdefault("rows", [])
        meta["rows_omitted"] = bool(meta.get("rows_external"))
        return JSONResponse(meta)

    job = audit.load_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return JSONResponse(_job_response(job))


@router.delete("/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, Any]:
    """Delete a retained job report (meta, row sidecar, CSVs) from data/audit/."""
    audit = _get_audit()
    unsafe = any(token in job_id for token in ("/", "\\", ".."))
    meta = None if unsafe else audit.load_job_meta(job_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if str((meta.get("summary") or {}).get("PROGRESS_STATUS") or "") == "running":
        raise HTTPException(
            status_code=409,
            detail="Job is still running — wait for it to finish before deleting",
        )
    if not audit.delete_job(job_id):
        raise HTTPException(status_code=404, detail="Job not found")
    return {"job_id": job_id, "deleted": True}


@router.post("/jobs/{job_id}/adsync")
async def record_job_adsync(job_id: str, request: JobAdsyncRequest) -> dict[str, Any]:
    """Attach a sync outcome to an import job.

    A staged live import runs the sync from the browser so it can report
    progress, and nothing wrote the result back — so `job.adsync` was null on
    every staged import, successful or not, and a report could not answer "did
    AD Connect run for this batch?" a week later. That is exactly the question
    asked when licences are missing.
    """
    audit = _get_audit()
    job = audit.load_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.run_type != "import":
        raise HTTPException(status_code=400, detail="Only import jobs carry a sync outcome")
    if job.dry_run:
        raise HTTPException(status_code=400, detail="Dry-run jobs do not run a sync")

    payload = request.model_dump()
    wait = {
        "status": payload.pop("wait_status", ""),
        "message": payload.pop("wait_message", ""),
        "last_successful_sync": payload.pop("last_successful_sync", ""),
    }
    job.adsync = {**payload, "recorded_by": "client", "wait": wait}
    audit.save_job(job)
    return _job_response(job, include_rows=False)


@router.post("/jobs/{job_id}/assign-licenses")
async def assign_job_licenses(job_id: str, request: AssignLicensesRequest | None = None) -> dict[str, Any]:
    body = request or AssignLicensesRequest()
    audit = _get_audit()
    job = audit.load_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.run_type != "import":
        raise HTTPException(status_code=400, detail="License assignment is only available for import jobs")
    if job.dry_run:
        raise HTTPException(status_code=400, detail="Dry-run jobs have no accounts to license")

    created_count = sum(1 for row in job.rows if row.get("status") == "CREATED")
    if created_count == 0:
        raise HTTPException(status_code=400, detail="No CREATED accounts in this job to license")

    service = get_service()

    if body.background:
        # A licence pass waits for Entra to see the accounts and then makes
        # several Graph calls per account, so 3,000 of them outlast any reverse
        # proxy. Run it here, and let the browser follow job.licensing.
        with _LICENSING_LOCK:
            if job_id in _LICENSING_RUNNING:
                # Already under way — a retry after a dropped connection must
                # attach to it, not start a second pass over the same accounts.
                current = audit.load_job(job_id) or job
                return {**_job_response(current, include_rows=False), "background": True}
            _LICENSING_RUNNING.add(job_id)
        try:
            _mark_licensing_running(audit, job)
        except Exception:
            with _LICENSING_LOCK:
                _LICENSING_RUNNING.discard(job_id)
            raise
        context = contextvars.copy_context()
        threading.Thread(
            target=context.run,
            args=(_assign_licenses_in_background, service, audit, job_id, body),
            name=f"licence-{job_id[:8]}",
            daemon=True,
        ).start()
        return {**_job_response(job, include_rows=False), "background": True}

    try:
        license_result = await asyncio.to_thread(
            service.assign_licenses_for_job,
            job,
            after_sync=False,
            sync_wait=body.sync_wait,
            require_sync_completed=body.sync_completed,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    job.licensing = license_result
    audit.save_job(job)
    response = _job_response(job)
    response["licensing"] = license_result
    return response


_LICENSING_LOCK = threading.Lock()
#: Import jobs whose licence pass is running in this process.
_LICENSING_RUNNING: set[str] = set()


def _mark_licensing_running(audit: Any, job: Any) -> None:
    """Mark the job busy where restart, update and the startup sweep look.

    `licensing.status` is what the browser follows. PROGRESS_STATUS on the
    summary is what makes a restart refuse and the next startup close the pass
    out — the same marker every other background job uses. Both come off when
    the pass ends.
    """
    job.licensing = {
        **(job.licensing or {}),
        "status": "running",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "message": "Waiting for Entra, then assigning M365 licenses…",
    }
    job.summary = {
        **{k: v for k, v in (job.summary or {}).items() if not k.startswith("PROGRESS_")},
        "PROGRESS_STATUS": "running",
        "PROGRESS_PHASE": "licensing",
    }
    audit.save_job_meta(job)


def _assign_licenses_in_background(service: Any, audit: Any, job_id: str, body: AssignLicensesRequest) -> None:
    try:
        job = audit.load_job(job_id)
        try:
            result = service.assign_licenses_for_job(
                job,
                after_sync=False,
                sync_wait=body.sync_wait,
                require_sync_completed=body.sync_completed,
            )
        except Exception as exc:
            _import_logger.exception("Background licence pass for %s stopped", job_id)
            result = {"status": "failed", "message": f"License assignment stopped: {exc}"}
        job.licensing = result
        job.summary = {k: v for k, v in (job.summary or {}).items() if not k.startswith("PROGRESS_")}
        audit.save_job(job)
    finally:
        with _LICENSING_LOCK:
            _LICENSING_RUNNING.discard(job_id)


@router.get("/jobs/{job_id}/report/{report_type}")
def download_job_report(job_id: str, report_type: str) -> FileResponse:
    key = report_type if report_type in REPORT_CATALOG else f"{report_type}_csv"
    definition = REPORT_CATALOG.get(key)
    if key == "student_sso_zip":
        # The zip is every SSO packet of the job in one file. This route is
        # REPORT_VIEW (readers have it, for the CSVs); the packets are guarded
        # by ARTIFACT_DOWNLOAD on the artifact route, and reaching all of them
        # through here at once was a way round that.
        operator = current_operator()
        if operator is not None and not operator.has(ARTIFACT_DOWNLOAD):
            raise HTTPException(
                status_code=403,
                detail=f"Downloading SSO documents needs the {ARTIFACT_DOWNLOAD} permission.",
            )
    path = _get_audit().report_file_path(job_id, key)
    if definition is None or path is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return FileResponse(
        path,
        media_type=definition["media_type"],
        filename=path.name,
        headers={"Cache-Control": "no-store"} if key == "student_sso_zip" else None,
    )


@router.get("/jobs/{job_id}/artifacts/{artifact_id}")
def download_job_artifact(job_id: str, artifact_id: str) -> FileResponse:
    if any(token in value for value in (job_id, artifact_id) for token in ("/", "\\", "..")):
        raise HTTPException(status_code=404, detail="Artifact not found")
    audit = _get_audit()
    meta = audit.load_job_meta(job_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    artifact = next(
        (
            item
            for item in (meta.get("artifacts") or [])
            if item.get("artifact_id") == artifact_id and item.get("kind") == "student_sso_pdf"
        ),
        None,
    )
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    path = audit.artifact_path(job_id, artifact_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=str(artifact.get("download_filename") or f"{artifact_id}.pdf"),
        headers={"Cache-Control": "no-store"},
    )
