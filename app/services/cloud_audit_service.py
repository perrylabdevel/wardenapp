from __future__ import annotations

import threading
import time
from typing import Any

from app.audit.logger import ImportJob, build_audit_logger
from app.azure.graph_client import GraphDirectoryClient
from app.config import get_settings, load_yaml_config, project_root
from app.transform.cloud_audit_analyze import (
    analyze_cloud_users,
    analyze_soft_deleted_users,
    graph_deleted_user_to_record,
    graph_user_to_record,
    non_person_finding,
)
from app.transform.person_classify import parse_non_person_config, partition_cloud_users

_CLOUD_AUDIT_CACHE: dict[str, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
_CLOUD_AUDIT_LOCK = threading.Lock()


def clear_cloud_audit_cache() -> None:
    with _CLOUD_AUDIT_LOCK:
        _CLOUD_AUDIT_CACHE.clear()


class CloudAuditService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())
        audit_cfg = self.config.get("ad_audit", {}) or {}
        self.audit_cfg = audit_cfg
        self.cloud_cfg = audit_cfg.get("cloud_audit", {}) or {}
        editor_cfg = self.config.get("user_editor", {}) or {}
        self.onmicrosoft_domain = editor_cfg.get("onmicrosoft_domain", "mvsu.onmicrosoft.com")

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

    def _load_graph_audit_cache(self, *, refresh: bool) -> dict[str, list[dict[str, Any]]]:
        audit_cfg = self.audit_cfg
        ttl = 0 if refresh else int(audit_cfg.get("graph_cache_seconds", 1800))
        include_soft_deleted = bool(self.cloud_cfg.get("include_soft_deleted", True))
        key = (
            f"{(self.settings.azure_tenant_id or 'default').strip().lower()}:audit:"
            f"{'with-deleted' if include_soft_deleted else 'active-only'}"
        )
        now = time.monotonic()
        if ttl > 0:
            with _CLOUD_AUDIT_LOCK:
                hit = _CLOUD_AUDIT_CACHE.get(key)
                if hit and hit[0] > now:
                    return hit[1]
        client = self._graph_client()
        payload = {
            "active": client.iter_all_users_for_audit(),
            "deleted": client.iter_deleted_users_for_audit() if include_soft_deleted else [],
        }
        if ttl > 0:
            with _CLOUD_AUDIT_LOCK:
                _CLOUD_AUDIT_CACHE[key] = (now + ttl, payload)
        return payload

    def _load_users_cached(self, *, refresh: bool) -> list[dict[str, Any]]:
        return self._load_graph_audit_cache(refresh=refresh)["active"]

    def run_audit(
        self,
        *,
        stale_days: int | None = None,
        refresh: bool = False,
    ) -> ImportJob:
        self.reload_config()
        if not self.cloud_cfg.get("enabled", True):
            raise ValueError("Full cloud audit is disabled in config.yaml (ad_audit.cloud_audit.enabled).")

        resolved_stale_days = stale_days if stale_days is not None else int(self.audit_cfg.get("stale_days", 365))
        cloud_only = bool(self.cloud_cfg.get("cloud_only", True))
        include_soft_deleted = bool(self.cloud_cfg.get("include_soft_deleted", True))
        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="cloud_audit",
            target_ou="Entra ID (cloud-only)" if cloud_only else "Entra ID",
        )

        graph_cache = self._load_graph_audit_cache(refresh=refresh)
        raw_users = graph_cache["active"]
        records = []
        skipped = 0
        synced_excluded = 0
        onprem_metadata_excluded = 0
        for raw in raw_users:
            record = graph_user_to_record(raw)
            if record is None:
                skipped += 1
                continue
            if cloud_only:
                if record.on_premises_sync_enabled is True:
                    synced_excluded += 1
                    continue
                if record.on_premises_sync_enabled is None and record.on_premises_dn.strip():
                    onprem_metadata_excluded += 1
                    continue
                if not record.cloud_only:
                    synced_excluded += 1
                    continue
            records.append(record)

        # Shared non-person filter (docs/FUTURE-NON-PERSON-FILTER.md, issue #3).
        non_person_cfg = parse_non_person_config(self.audit_cfg)
        records, non_person = partition_cloud_users(records, non_person_cfg)

        findings, summary = analyze_cloud_users(
            records,
            stale_days=resolved_stale_days,
            disabled_ou=self.audit_cfg.get("disabled_ou", ""),
            exclude_stale_for_disabled=bool(self.audit_cfg.get("exclude_stale_for_disabled", True)),
            include_stale_onmicrosoft=bool(self.cloud_cfg.get("include_stale_onmicrosoft", True)),
            onmicrosoft_domain=self.onmicrosoft_domain,
        )
        summary["USERS_SCANNED"] = len(records) + len(non_person)
        summary["STALE_THRESHOLD_DAYS"] = resolved_stale_days
        non_person_issues: list[dict[str, str]] = []
        if non_person:
            if non_person_cfg.mode == "report":
                findings.extend(
                    non_person_finding(
                        user, reason=classification.reason, likelihood=classification.likelihood
                    )
                    for user, classification in non_person
                )
                summary["NON_PERSON"] = len(non_person)
                non_person_issues.append(
                    {
                        "code": "NON_PERSON_FILTER",
                        "message": (
                            f"Tagged {len(non_person)} non-person account(s) as NON_PERSON "
                            "(person-only filter in report mode)."
                        ),
                    }
                )
            else:
                summary["NON_PERSON_EXCLUDED"] = len(non_person)
                non_person_issues.append(
                    {
                        "code": "NON_PERSON_FILTER",
                        "message": (
                            f"Excluded {len(non_person)} non-person account(s) "
                            "(person-only filter enabled)."
                        ),
                    }
                )
        if skipped:
            summary["USERS_SKIPPED"] = skipped
        if synced_excluded:
            summary["USERS_SYNCED_EXCLUDED"] = synced_excluded
        if onprem_metadata_excluded:
            summary["USERS_ONPREM_METADATA_EXCLUDED"] = onprem_metadata_excluded

        deleted_scanned = 0
        if include_soft_deleted:
            deleted_records = []
            for raw in graph_cache.get("deleted", []):
                record = graph_deleted_user_to_record(raw)
                if record is None:
                    continue
                deleted_records.append(record)
            deleted_scanned = len(deleted_records)
            deleted_findings, deleted_summary = analyze_soft_deleted_users(deleted_records)
            findings.extend(deleted_findings)
            for key, value in deleted_summary.items():
                summary[key] = summary.get(key, 0) + value
            if deleted_scanned:
                summary["DELETED_USERS_SCANNED"] = deleted_scanned

        job.rows = findings
        job.summary = summary
        note = "fresh Graph pull (cache bypassed)" if refresh else "Graph user list may use cache"
        scope = "cloud-only Entra" if cloud_only else "Entra"
        excluded_parts: list[str] = []
        if synced_excluded:
            excluded_parts.append(f"{synced_excluded} hybrid-synced")
        if onprem_metadata_excluded:
            excluded_parts.append(
                f"{onprem_metadata_excluded} with on-prem DN but no active sync (use AD audit)"
            )
        excluded_note = ""
        if excluded_parts:
            excluded_note = f" Excluded {'; '.join(excluded_parts)}."
        deleted_note = ""
        if deleted_scanned:
            deleted_note = f" Included {deleted_scanned} soft-deleted Entra user(s)."
        job.issues = [
            {
                "code": "CLOUD_AUDIT_COMPLETE",
                "message": (
                    f"Scanned {len(records) + len(non_person)} {scope} user(s) "
                    f"(stale threshold {resolved_stale_days} days); {note}.{excluded_note}{deleted_note}"
                ),
            },
            *non_person_issues,
        ]
        if skipped:
            job.issues.append(
                {
                    "code": "CLOUD_AUDIT_SKIPPED",
                    "message": f"Skipped {skipped} directory object(s) without mail/UPN.",
                }
            )
        self.audit.save_job(job)
        return job
