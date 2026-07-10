from __future__ import annotations

import threading
import time
from typing import Any

from app.ad.exo import ExoExecutionError, run_exo_script
from app.audit.logger import ImportJob, build_audit_logger
from app.azure.graph_client import GraphDirectoryClient
from app.config import get_settings, load_yaml_config, project_root
from app.transform.cloud_alias_scan import (
    apply_exo_precheck_to_findings,
    is_exo_alias_healthy,
    resolve_exo_proxies_for_finding,
    scan_users_for_stale_onmicrosoft,
    summarize_cloud_alias_findings,
)
from app.transform.exo_script import (
    CloudAliasPlan,
    build_batch_alias_fix_script,
    parse_batch_alias_output,
    plan_cloud_alias_fix,
)

_CLOUD_ALIAS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CLOUD_ALIAS_LOCK = threading.Lock()


def clear_cloud_alias_cache() -> None:
    with _CLOUD_ALIAS_LOCK:
        _CLOUD_ALIAS_CACHE.clear()


class CloudAliasService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())
        audit_cfg = self.config.get("ad_audit", {}) or {}
        self.cloud_cfg = audit_cfg.get("cloud_alias", {}) or {}
        if not self.cloud_cfg:
            # Legacy: cloud_alias was briefly nested under licensing in config.yaml.
            self.cloud_cfg = (self.config.get("licensing", {}) or {}).get("cloud_alias", {}) or {}
        editor_cfg = self.config.get("user_editor", {}) or {}
        self.onmicrosoft_domain = editor_cfg.get("onmicrosoft_domain", "mvsu.onmicrosoft.com")
        self.exo_cfg = editor_cfg.get("exo", {}) or {}

    def _exo_precheck_enabled(self, *, for_scan: bool = False) -> bool:
        if for_scan and not self.cloud_cfg.get("exo_precheck_scan", False):
            return False
        if not for_scan and not self.cloud_cfg.get("exo_precheck", True):
            return False
        if not self.exo_cfg.get("enabled", True):
            return False
        return str(self.exo_cfg.get("execution", "manual")).lower() in ("winrm", "local")

    def _fetch_exo_proxies(self, identities: list[str]) -> dict[str, list[str] | str]:
        from app.ad.exo import ExoExecutionError, fetch_mailboxes_email_addresses

        if not identities:
            return {}
        batch_max = int(self.cloud_cfg.get("batch_max", 50))
        merged: dict[str, list[str] | str] = {}
        for start in range(0, len(identities), batch_max):
            chunk = identities[start : start + batch_max]
            try:
                merged.update(
                    fetch_mailboxes_email_addresses(
                        chunk,
                        exo_config=self.exo_cfg,
                        bind_user=self.settings.ad_bind_user,
                        bind_password=self.settings.ad_bind_password,
                        adsync_config=self.config.get("adsync", {}),
                    )
                )
            except ExoExecutionError as exc:
                for identity in chunk:
                    merged.setdefault(identity, str(exc))
        return merged

    def _precheck_findings(
        self,
        findings: list[dict[str, Any]],
        *,
        for_scan: bool = False,
    ) -> tuple[list[dict[str, Any]], str | None]:
        if not findings or not self._exo_precheck_enabled(for_scan=for_scan):
            for row in findings:
                row.setdefault("actionable", True)
            return findings, None

        identities: list[str] = []
        seen: set[str] = set()
        for row in findings:
            for identity in (row.get("user_principal_name"), row.get("mail")):
                text = str(identity or "").strip()
                key = text.casefold()
                if text and key not in seen:
                    seen.add(key)
                    identities.append(text)

        try:
            exo_results = self._fetch_exo_proxies(identities)
        except Exception as exc:
            for row in findings:
                row.setdefault("actionable", True)
            return findings, str(exc)

        return (
            apply_exo_precheck_to_findings(
                findings,
                exo_results,
                onmicrosoft_domain=self.onmicrosoft_domain,
            ),
            None,
        )

    def _skip_if_exo_healthy(self, item: dict[str, Any], exo_results: dict[str, list[str] | str]) -> bool:
        mail = str(item.get("mail") or "").strip()
        upn = str(item.get("user_principal_name") or mail).strip()
        exo_hit = resolve_exo_proxies_for_finding(item, exo_results)
        return isinstance(exo_hit, list) and is_exo_alias_healthy(
            mail=mail,
            upn=upn,
            exo_proxies=exo_hit,
            onmicrosoft_domain=self.onmicrosoft_domain,
        )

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

    def _load_users_cached(self, *, refresh: bool) -> list[dict[str, Any]]:
        audit_cfg = self.config.get("ad_audit", {}) or {}
        ttl = 0 if refresh else int(audit_cfg.get("graph_cache_seconds", 1800))
        key = (self.settings.azure_tenant_id or "default").strip().lower()
        now = time.monotonic()
        if ttl > 0:
            with _CLOUD_ALIAS_LOCK:
                hit = _CLOUD_ALIAS_CACHE.get(key)
                if hit and hit[0] > now:
                    return hit[1]
        users = self._graph_client().iter_all_users()
        if ttl > 0:
            with _CLOUD_ALIAS_LOCK:
                _CLOUD_ALIAS_CACHE[key] = (now + ttl, users)
        return users

    def run_audit(self, *, refresh: bool = False) -> ImportJob:
        self.reload_config()
        if not self.cloud_cfg.get("enabled", True):
            raise ValueError("Cloud alias audit is disabled in config.yaml (ad_audit.cloud_alias.enabled).")

        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="cloud_alias_audit",
            target_ou="Entra ID",
        )
        users = self._load_users_cached(refresh=refresh)
        include_disabled = bool(self.cloud_cfg.get("include_disabled", False))
        findings = scan_users_for_stale_onmicrosoft(
            users,
            onmicrosoft_domain=self.onmicrosoft_domain,
            include_disabled=include_disabled,
        )
        exo_note = ""
        if findings:
            findings, exo_error = self._precheck_findings(findings, for_scan=True)
            if exo_error:
                exo_note = f" EXO pre-check failed ({exo_error}) — showing Graph-only results."
            elif self._exo_precheck_enabled(for_scan=True):
                lag = sum(1 for row in findings if row.get("category") == "GRAPH_LAG")
                if lag:
                    exo_note = f" EXO pre-check: {lag} Graph-lag row(s) excluded from remediation."
        summary = summarize_cloud_alias_findings(findings, users_scanned=len(users))
        job.rows = findings
        job.summary = summary
        note = "fresh Graph pull (cache bypassed)" if refresh else "Graph user list may use cache"
        job.issues = [
            {
                "code": "CLOUD_ALIAS_SCAN_COMPLETE",
                "message": (
                    f"Scanned {len(users)} Entra users — {summary.get('ACTIONABLE', len(findings))} "
                    f"actionable stale alias(es), {summary.get('GRAPH_LAG', 0)} Graph-lag; {note}.{exo_note}"
                ),
            }
        ]
        self.audit.save_job(job)
        return job

    def remediate(
        self,
        rows: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> ImportJob:
        self.reload_config()
        if not rows:
            raise ValueError("Select at least one cloud alias finding to fix.")

        batch_max = int(self.cloud_cfg.get("batch_max", 50))
        if len(rows) > batch_max:
            raise ValueError(f"Batch cap is {batch_max} mailboxes per run — select fewer rows.")

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="cloud_alias_batch_fix",
            target_ou="Exchange Online",
        )

        plans: list[CloudAliasPlan] = []
        plan_rows: list[dict[str, Any]] = []
        exo_results: dict[str, list[str] | str] = {}
        if self._exo_precheck_enabled():
            identities: list[str] = []
            seen: set[str] = set()
            for item in rows:
                for identity in (item.get("user_principal_name"), item.get("mail")):
                    text = str(identity or "").strip()
                    key = text.casefold()
                    if text and key not in seen:
                        seen.add(key)
                        identities.append(text)
            try:
                exo_results = self._fetch_exo_proxies(identities)
            except Exception as exc:
                exo_results = {identity: str(exc) for identity in identities}

        for item in rows:
            if item.get("category") == "GRAPH_LAG" or item.get("actionable") is False:
                row = {
                    **item,
                    "status": "EXO_OK_SKIPPED",
                    "messages": ["Graph lag only — Exchange Online aliases are already correct"],
                }
                self.audit.append_event(job, row)
                continue
            if exo_results and self._skip_if_exo_healthy(item, exo_results):
                row = {
                    **item,
                    "status": "EXO_OK_SKIPPED",
                    "messages": ["Exchange Online aliases already correct — skipped fix"],
                }
                self.audit.append_event(job, row)
                continue
            mail = str(item.get("mail") or "").strip()
            upn = str(item.get("user_principal_name") or mail).strip()
            plan_data = item.get("plan") or {}
            if plan_data.get("has_changes"):
                plan = CloudAliasPlan(
                    identity=str(plan_data.get("identity") or upn),
                    add=list(plan_data.get("add") or []),
                    remove=list(plan_data.get("remove") or []),
                )
            else:
                proxies = [str(item.get("stale_alias") or "")]
                plan = plan_cloud_alias_fix(
                    proxies,
                    mail=mail,
                    upn=upn,
                    onmicrosoft_domain=self.onmicrosoft_domain,
                )
            if not plan.has_changes:
                row = {**item, "status": "SKIPPED", "messages": ["No onmicrosoft alias changes needed"]}
                self.audit.append_event(job, row)
                continue
            plans.append(plan)
            plan_rows.append({**item, "plan": plan.to_dict()})

        if not plans:
            self.audit.summarize(job)
            self.audit.save_job(job)
            return job

        script = build_batch_alias_fix_script(
            plans,
            app_id=str(self.exo_cfg.get("app_id", "")),
            certificate_thumbprint=str(self.exo_cfg.get("certificate_thumbprint", "")),
            organization=str(self.exo_cfg.get("organization", self.onmicrosoft_domain)),
            stop_after_failures=int(self.cloud_cfg.get("stop_after_failures", 5)),
        )
        execution = str(self.exo_cfg.get("execution", "manual")).lower()

        if dry_run:
            for item, plan in zip(plan_rows, plans, strict=True):
                row = {
                    **item,
                    "status": "DRY_CLOUD_FIX",
                    "execution": execution,
                    "script": script,
                    "messages": [
                        f"Would add {len(plan.add)} and remove {len(plan.remove)} onmicrosoft alias(es)"
                    ],
                }
                self.audit.append_event(job, row)
        elif execution == "manual":
            for item in plan_rows:
                row = {
                    **item,
                    "status": "MANUAL",
                    "execution": execution,
                    "script": script,
                    "messages": ["Run the generated batch script in Exchange Online PowerShell."],
                }
                self.audit.append_event(job, row)
        elif not self.exo_cfg.get("enabled", True):
            raise ValueError("EXO remediation is disabled (user_editor.exo.enabled).")
        else:
            try:
                result = run_exo_script(
                    script,
                    exo_config=self.exo_cfg,
                    bind_user=self.settings.ad_bind_user,
                    bind_password=self.settings.ad_bind_password,
                    adsync_config=self.config.get("adsync", {}),
                )
                outcomes = parse_batch_alias_output(result.get("output") or "")
            except ExoExecutionError as exc:
                for item in plan_rows:
                    row = {**item, "status": "FAILED", "messages": [str(exc)], "script": script}
                    self.audit.append_event(job, row)
                self.audit.summarize(job)
                self.audit.save_job(job)
                return job

            for item, plan in zip(plan_rows, plans, strict=True):
                outcome = outcomes.get(plan.identity, "missing from EXO output")
                if outcome == "OK":
                    row = {
                        **item,
                        "status": "FIXED",
                        "messages": ["Cloud onmicrosoft alias updated"],
                        "target_host": result.get("target", ""),
                    }
                else:
                    row = {**item, "status": "FAILED", "messages": [outcome]}
                self.audit.append_event(job, row)

        self.audit.summarize(job)
        self.audit.save_job(job)
        return job
