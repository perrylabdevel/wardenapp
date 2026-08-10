"""Find every sync error, say why, and offer the repair that clears it.

The tenant's "Sync errors detected on your Microsoft Entra Connect service"
alert gives a count and a timestamp. Warden already had the two halves needed to
turn that into an answer — a per-object connector-space diagnostic and a Graph
client — but nothing that asked the question the alert asks: *what is failing on
this sync, across the whole tenant, and what clears it.*

This service answers it in two passes and one job:

* **Entra** is asked which accounts carry unresolved `onPremisesProvisioningErrors`.
  That is the tenant's own count — the number in the email.
* **The sync host** is asked for the engine's state: scheduler, service, per
  connector run history, unconfirmed exports, and the Application event log,
  which is where the *cause* of a crashed import is named.

Either half can fail on its own without taking the scan down: a sync host that
cannot be reached still leaves the account errors worth reading, and a tenant
without Graph configured still leaves the connector diagnosis. What is missing
is always said out loud — a scan that quietly checked half of what it claims is
worse than one that refuses.

Healing is deliberately narrow. Connector repairs come from a whitelist in
`app.ad.sync`; the account repair delegates to the proxy heal the user editor
already owns, so there is one write path per repair rather than two. Everything
else is reported with the manual steps and no button.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from app.ad.sync import AdSyncError, SyncExecution, collect_sync_health, run_sync_heal
from app.audit.logger import ImportJob
from app.services.base import ConfigBackedService
from app.transform.sync_diagnose import parse_diagnostics
from app.transform.sync_errors import (
    ACTION_HEAL_PROXIES,
    HEAL_ACTIONS,
    SCOPE_ACCOUNT,
    build_sync_error_rows,
    summarize_sync_errors,
    validate_heal_request,
)

#: Entra's user list, cached the same way the cloud audit caches its own — the
#: scan is expected to be re-run while working through the findings, and a
#: 6,600-user page walk per refresh would make that unpleasant.
_SYNC_ERROR_CACHE: dict[str, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
_SYNC_ERROR_LOCK = threading.Lock()


def _connection_note(payload: dict[str, Any], configured_account: str) -> str:
    """How the sync host answered: as whom, and with what token.

    The elevation is the part that matters. Run history, connector-space
    lookups and every engine repair go through a named pipe that refuses an
    unelevated caller, so "connected as X (not elevated)" is the whole
    explanation for a scan that could only read half the engine — and the line
    an operator checks after pointing AD_SYNC_USER at a local administrator.
    """
    run_as = str(payload.get("RunAs") or configured_account or "unknown account")
    elevated = payload.get("Elevated")
    if elevated is True:
        token = "elevated"
    elif elevated is False:
        token = "NOT elevated - the named-pipe checks and every repair will be refused"
    else:
        token = "elevation unknown"
    return f"Connected to the sync host as {run_as} ({token})."


class SyncHealthService(ConfigBackedService):
    def configure(self) -> None:
        self.adsync_cfg = self.config.get("adsync", {}) or {}
        self.sync_health_cfg = self.adsync_cfg.get("health", {}) or {}

    # ------------------------------------------------------------- helpers

    def _execution(self) -> SyncExecution:
        return SyncExecution(self.adsync_cfg.get("execution", "local"))

    def _sync_host_kwargs(self, *, timeout_seconds: int) -> dict[str, Any]:
        execution = self._execution()
        return {
            "powershell_path": self.adsync_cfg.get("powershell_path", "powershell.exe"),
            "timeout_seconds": timeout_seconds,
            "execution": execution,
            "expected_host": self.adsync_cfg.get("host", "MVSU-AZURE"),
            "winrm_host": self.adsync_cfg.get("winrm_host"),
            "require_local_host": self.adsync_cfg.get(
                "require_local_host", execution == SyncExecution.LOCAL
            ),
            **self._sync_host_auth(),
            "adsync_config": self.adsync_cfg,
        }

    def _load_cloud_objects(self, *, refresh: bool) -> dict[str, list[dict[str, Any]]]:
        """Users, groups and contacts — the three kinds the tenant report counts.

        Groups and contacts are best effort. A tenant that refuses either read
        still gets the user half plus a named gap, which is the same contract
        the two halves of the scan follow.
        """
        ttl = 0 if refresh else int((self.config.get("ad_audit", {}) or {}).get("graph_cache_seconds", 1800))
        key = (self.settings.azure_tenant_id or "default").strip().lower()
        now = time.monotonic()
        if ttl > 0:
            with _SYNC_ERROR_LOCK:
                hit = _SYNC_ERROR_CACHE.get(key)
                if hit and hit[0] > now:
                    return hit[1]

        graph = self._graph_client()
        collected: dict[str, list[dict[str, Any]]] = {
            "users": graph.iter_users_for_sync_errors(),
            "groups": [],
            "contacts": [],
            "errors": [],
        }
        for name, reader in (
            ("groups", graph.iter_groups_for_sync_errors),
            ("contacts", graph.iter_contacts_for_sync_errors),
        ):
            try:
                collected[name] = reader()
            except Exception as exc:
                collected["errors"].append(f"{name}: {exc}")

        if ttl > 0:
            with _SYNC_ERROR_LOCK:
                _SYNC_ERROR_CACHE[key] = (now + ttl, collected)
        return collected

    # ---------------------------------------------------------------- scan

    def scan(self, *, refresh: bool = False) -> ImportJob:
        """One job holding every sync error, connector-wide findings first."""
        self.reload_config()

        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="sync_health",
            target_ou=str(self.adsync_cfg.get("host", "")),
        )

        connector_payload: dict[str, Any] = {}
        connector_error = ""
        target_host = ""
        if self.adsync_cfg.get("enabled", False):
            try:
                raw = collect_sync_health(
                    **self._sync_host_kwargs(
                        timeout_seconds=min(int(self.adsync_cfg.get("timeout_seconds", 300)), 180)
                    ),
                    event_hours=int(self.sync_health_cfg.get("event_hours", 24)),
                    runs_per_connector=int(self.sync_health_cfg.get("runs_per_connector", 10)),
                )
                connector_payload = parse_diagnostics(raw.get("raw", ""))
                target_host = str(raw.get("target_host") or "")
                if not connector_payload:
                    connector_error = (
                        "The sync host answered, but its reply was not readable JSON — "
                        "connector findings were skipped."
                    )
            except AdSyncError as exc:
                connector_error = str(exc)
        else:
            connector_error = "AD sync is disabled in config.yaml (adsync.enabled)."

        cloud: dict[str, list[dict[str, Any]]] = {"users": [], "groups": [], "contacts": [], "errors": []}
        cloud_error = ""
        if self._graph_configured():
            try:
                cloud = self._load_cloud_objects(refresh=refresh)
            except Exception as exc:
                cloud_error = str(exc)
        else:
            cloud_error = (
                "Microsoft Graph is not configured, so Entra's own provisioning errors "
                "could not be read."
            )
        cloud_users = cloud["users"]

        if connector_error and cloud_error:
            # Neither half answered. An empty findings list would read as "the
            # sync is healthy", which is the one thing it does not mean.
            raise ValueError(
                "Sync health could not be read from either side. "
                f"Sync host: {connector_error} Entra: {cloud_error}"
            )

        rows = build_sync_error_rows(
            connector_payload=connector_payload,
            cloud_users=[item for item in cloud_users if item.get("onPremisesProvisioningErrors")],
            cloud_groups=[item for item in cloud["groups"] if item.get("onPremisesProvisioningErrors")],
            cloud_contacts=[item for item in cloud["contacts"] if item.get("onPremisesProvisioningErrors")],
        )
        for row in rows:
            row.setdefault("status", row.get("severity", "info").upper())
            row["target_host"] = target_host
            self.audit.append_event(job, row)

        job.summary = summarize_sync_errors(
            rows,
            users_scanned=len(cloud_users),
            groups_scanned=len(cloud["groups"]),
            contacts_scanned=len(cloud["contacts"]),
            connector_checked=not connector_error,
        )
        blockers = job.summary.get("BLOCKERS", 0)
        job.issues = [
            {
                "code": "SYNC_HEALTH_SCAN_COMPLETE",
                "message": (
                    f"{len(rows)} finding(s) — {job.summary.get('CONNECTOR_FINDINGS', 0)} on the "
                    f"sync engine, {job.summary.get('ACCOUNT_ERRORS', 0)} on directory objects; "
                    f"{blockers} blocker(s)."
                ),
            },
            # What the scan actually read, every time. A zero finding count is
            # only meaningful beside the counts behind it: this scan once
            # reported a clean engine because the run-history call had failed,
            # and nothing on screen said how many runs it had looked at.
            {
                "code": "SYNC_HEALTH_COVERAGE",
                "message": (
                    f"Read {len(connector_payload.get('Connectors') or [])} connector(s), "
                    f"{sum(len(item.get('Runs') or []) for item in connector_payload.get('Connectors') or [])} "
                    f"run result(s), {len(connector_payload.get('Events') or [])} event log "
                    f"entr(ies); {len(cloud_users)} Entra user(s), {len(cloud['groups'])} group(s), "
                    f"{len(cloud['contacts'])} contact(s). "
                    # Who and how, because that is what decides whether the
                    # named-pipe checks could run at all - and it is the only way
                    # to confirm a configured AD_SYNC_USER actually took effect
                    # without reading a password anywhere.
                    + _connection_note(connector_payload, self._sync_host_account())
                ),
            },
        ]
        if job.summary.get("CHECKS_SKIPPED"):
            job.issues.append(
                {
                    "code": "SYNC_HEALTH_INCOMPLETE",
                    "message": (
                        f"{job.summary['CHECKS_SKIPPED']} check(s) on the sync host could not run — "
                        "see the CHECK_DID_NOT_RUN rows. These results are incomplete, not clean."
                    ),
                }
            )
        for code, message in (
            ("SYNC_HOST_UNREADABLE", connector_error),
            ("ENTRA_UNREADABLE", cloud_error),
            (
                "ENTRA_PARTIAL",
                "; ".join(cloud["errors"]) if cloud["errors"] else "",
            ),
        ):
            if message:
                job.issues.append({"code": code, "message": message})
        self.audit.save_job(job)
        return job

    # ---------------------------------------------------------------- heal

    def heal(
        self,
        action: str,
        rows: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> ImportJob:
        """Apply one repair. Account repairs delegate; connector repairs run here."""
        self.reload_config()
        definition = validate_heal_request(action, rows)

        if definition["scope"] == SCOPE_ACCOUNT:
            return self._heal_accounts(action, rows, dry_run=dry_run)
        return self._heal_connector(action, rows, dry_run=dry_run)

    def _heal_accounts(
        self,
        action: str,
        rows: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> ImportJob:
        """Hand the write to the service that already owns it.

        Proxy heal is reviewed, job-logged and preserves non-SMTP addresses. A
        second copy of it living here would be a second copy to keep correct,
        and the first one to drift.
        """
        if action != ACTION_HEAL_PROXIES:
            raise ValueError(f"'{action}' has no account-level implementation.")

        targets: list[str] = []
        for row in rows:
            dn = str(row.get("distinguished_name") or "").strip()
            if not dn:
                raise ValueError(
                    "A row without an on-prem distinguished name cannot be healed on-prem — "
                    f"'{row.get('display_name') or row.get('user_principal_name') or 'unnamed'}' "
                    "is cloud-mastered."
                )
            if dn not in targets:
                targets.append(dn)

        from app.services.user_editor_service import UserEditorService

        return UserEditorService().bulk_heal_proxies(targets, dry_run=dry_run)

    def _heal_connector(
        self,
        action: str,
        rows: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> ImportJob:
        definition = HEAL_ACTIONS[action]
        if not self.adsync_cfg.get("enabled", False):
            raise ValueError("AD sync is disabled in config.yaml (adsync.enabled).")

        # A connector repair is one action on one engine however many rows are
        # ticked. Taking the connector and attribute from the first row that
        # carries them keeps the operator from retyping what the scan just read.
        connector = ""
        attribute = ""
        for row in rows:
            connector = connector or str(row.get("connector") or "").strip()
            attribute = attribute or str(row.get("schema_attribute") or "").strip()

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="sync_heal",
            target_ou=str(self.adsync_cfg.get("host", "")),
        )
        row: dict[str, Any] = {
            "action": action,
            "display_name": definition["label"],
            "scope": definition["scope"],
            "connector": connector,
            "schema_attribute": attribute,
            "details": definition["summary"],
            "reason": definition["detail"],
        }

        if dry_run:
            row["status"] = "DRY_HEAL"
            row["messages"] = [
                f"Would run '{definition['label']}' on "
                f"{self.adsync_cfg.get('host', 'the sync host')}"
                + (f" for connector '{connector}'" if connector else "")
                + (f", attribute '{attribute}'" if attribute else "")
                + ".",
                definition["detail"],
            ]
            self.audit.append_event(job, row)
            self.audit.summarize(job)
            self.audit.save_job(job)
            return job

        try:
            result = run_sync_heal(
                action,
                connector=connector,
                attribute=attribute,
                **self._sync_host_kwargs(
                    timeout_seconds=int(self.sync_health_cfg.get("heal_timeout_seconds", 900))
                ),
            )
        except AdSyncError as exc:
            row["status"] = "FAILED"
            row["messages"] = [str(exc)]
            self.audit.append_event(job, row)
            self.audit.summarize(job)
            self.audit.save_job(job)
            return job

        payload = parse_diagnostics(result.get("raw", ""))
        steps = [str(step) for step in (payload.get("Steps") or [])]
        row["status"] = str(payload.get("Status") or "APPLIED")
        row["target_host"] = str(result.get("target_host") or "")
        row["messages"] = [
            message
            for message in [str(payload.get("Message") or ""), *steps]
            if message
        ] or ["The repair ran and reported nothing."]
        self.audit.append_event(job, row)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job
