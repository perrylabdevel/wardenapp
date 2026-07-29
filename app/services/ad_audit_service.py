from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.ad.audit_analyze import analyze_users, non_person_finding
from app.ad.compare_analyze import compare_source_to_ad
from app.ad.client import ADClient, build_ad_config, excluded_ous_from_config
from app.ad.user_record import ADUserRecord, filter_excluded_ous
from app.audit.logger import AuditLogger, ImportJob, build_audit_logger
from app.azure.graph_client import GraphSignInClient
from app.config import get_settings, load_yaml_config, project_root
from app.services.snapshot_service import DirectorySnapshot, SnapshotService
from app.transform.source_parser import SourceRow
from app.transform.person_classify import parse_non_person_config, partition_ad_users
from app.transform.name_lookup import (
    build_ldap_candidate_filter,
    build_match_index,
    match_queries,
    match_query,
    parse_names_text,
    summarize_rows,
)

# Process-wide TTL caches so an audit followed by a compare (or a repeat audit)
# reuses one expensive AD scan / Graph fetch instead of redoing them.
# Scan entries are (expires_at, users, scanned_at) — the scan time is what the
# directory toolbar renders as "scanned N minutes ago".
_SCAN_CACHE: dict[tuple[str, bool], tuple[float, list[ADUserRecord], float]] = {}
_SCAN_LOCK = threading.Lock()
_GRAPH_CACHE: dict[str, tuple[float, tuple[dict[str, Any], list[dict[str, str]]]]] = {}
_GRAPH_LOCK = threading.Lock()


def clear_caches() -> None:
    """Drop cached AD scans and Graph snapshots (used by tests)."""
    with _SCAN_LOCK:
        _SCAN_CACHE.clear()
    with _GRAPH_LOCK:
        _GRAPH_CACHE.clear()


def cached_scan_age_seconds(search_base: str, exclude_machine_accounts: bool) -> int | None:
    """Age of the cached scan, or None when no fresh entry exists.

    The directory view reports this so an operator can see whether they are
    looking at a live sweep or a cached one before acting on it.
    """
    key = (search_base, exclude_machine_accounts)
    now = time.monotonic()
    with _SCAN_LOCK:
        hit = _SCAN_CACHE.get(key)
        if hit and hit[0] > now:
            return max(0, int(now - hit[2]))
    return None


def _snapshot_cloud_issues(snapshot: DirectorySnapshot) -> list[dict[str, str]]:
    """Report the snapshot's M365 state in the audit's own issue vocabulary."""
    m365 = snapshot.sources.get("m365", {})
    if m365.get("ok"):
        return [
            {
                "code": "M365_SIGNIN_OK",
                "message": f"M365 sign-in data for {m365.get('count', 0)} account(s)",
            }
        ]
    return [
        {
            "code": "M365_SIGNIN_SKIPPED",
            "message": m365.get("error") or "M365 sign-in data is not in this snapshot",
        }
    ]


class AdAuditService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.snapshot_service = SnapshotService()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())

    def get_config_summary(self) -> dict[str, Any]:
        adsync = self.config.get("adsync", {})
        audit_cfg = self.config.get("ad_audit", {})
        base_dn = (self.config.get("ad", {}).get("base_dn") or "").strip()
        return {
            "search_base": (audit_cfg.get("search_base") or base_dn).strip(),
            "stale_days": audit_cfg.get("stale_days", 365),
            "exclude_machine_accounts": audit_cfg.get("exclude_machine_accounts", True),
            "include_cloud_sign_in": audit_cfg.get("include_cloud_sign_in", True),
            "graph_configured": self._graph_client() is not None,
            "disabled_ou": audit_cfg.get("disabled_ou", ""),
            "exclude_ous": audit_cfg.get("exclude_ous", []),
            "non_person": {
                "enabled": bool((audit_cfg.get("non_person") or {}).get("enabled", False)),
                "mode": (audit_cfg.get("non_person") or {}).get("mode", "exclude"),
                "strict": bool((audit_cfg.get("non_person") or {}).get("strict", False)),
            },
        }

    def _graph_client(self) -> GraphSignInClient | None:
        settings = self.settings
        if not all([settings.azure_tenant_id, settings.azure_client_id, settings.azure_client_secret]):
            return None
        try:
            return GraphSignInClient(
                settings.azure_tenant_id,
                settings.azure_client_id,
                settings.azure_client_secret,
            )
        except ValueError:
            return None

    def _load_cloud_sign_in(self, audit_cfg: dict[str, Any]) -> tuple[dict[str, datetime], list[dict[str, str]]]:
        issues: list[dict[str, str]] = []
        if not audit_cfg.get("include_cloud_sign_in", True):
            return {}, issues

        client = self._graph_client()
        if client is None:
            issues.append(
                {
                    "code": "M365_SIGNIN_SKIPPED",
                    "message": (
                        "M365 sign-in check skipped — set AZURE_TENANT_ID, "
                        "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env"
                    ),
                }
            )
            return {}, issues

        try:
            snapshot = client.fetch_sign_in_by_identity()
        except Exception as exc:
            issues.append(
                {
                    "code": "M365_SIGNIN_FAILED",
                    "message": f"M365 sign-in check failed: {exc}",
                }
            )
            return {}, issues

        issues.append(
            {
                "code": "M365_SIGNIN_LOADED",
                "message": (
                    f"Loaded M365 sign-in activity for {snapshot.users_seen} Entra users "
                    f"({len(snapshot.by_identity)} identity keys)"
                ),
            }
        )
        return snapshot.by_identity, issues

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

    def _filter_scanned_users(self, users: list[ADUserRecord]) -> tuple[list[ADUserRecord], int]:
        exclude_ous = self.config.get("ad_audit", {}).get("exclude_ous", [])
        filtered = filter_excluded_ous(users, exclude_ous)
        return filtered, len(users) - len(filtered)

    def _scan_users_cached(
        self, search_base: str, exclude_machine_accounts: bool, ttl: int
    ) -> list[ADUserRecord]:
        key = (search_base, exclude_machine_accounts)
        now = time.monotonic()
        if ttl > 0:
            with _SCAN_LOCK:
                hit = _SCAN_CACHE.get(key)
                if hit and hit[0] > now:
                    return hit[1]
        with self._ad_client() as client:
            users = client.scan_users(search_base, exclude_machine_accounts=exclude_machine_accounts)
        if ttl > 0:
            with _SCAN_LOCK:
                _SCAN_CACHE[key] = (now + ttl, users, time.monotonic())
        return users

    def cached_user_scan(
        self, search_base: str, exclude_machine_accounts: bool, ttl: int
    ) -> list[ADUserRecord]:
        """Public entry point to the shared scan cache (used by directory browse)."""
        return self._scan_users_cached(search_base, exclude_machine_accounts, ttl)

    def _load_cloud_sign_in_cached(
        self, audit_cfg: dict[str, Any], ttl: int | None = None
    ) -> tuple[dict[str, Any], list[dict[str, str]]]:
        if not audit_cfg.get("include_cloud_sign_in", True):
            return self._load_cloud_sign_in(audit_cfg)
        resolved_ttl = int(audit_cfg.get("graph_cache_seconds", 1800)) if ttl is None else ttl
        key = (self.settings.azure_tenant_id or "default").strip().lower()
        now = time.monotonic()
        if resolved_ttl > 0:
            with _GRAPH_LOCK:
                hit = _GRAPH_CACHE.get(key)
                if hit and hit[0] > now:
                    return hit[1]
        result = self._load_cloud_sign_in(audit_cfg)
        # Only cache a successful load so transient failures aren't pinned for the TTL.
        if resolved_ttl > 0 and result[0]:
            with _GRAPH_LOCK:
                _GRAPH_CACHE[key] = (now + resolved_ttl, result)
        return result

    def run_audit(
        self,
        *,
        search_base: str | None = None,
        stale_days: int | None = None,
        refresh: bool = False,
    ) -> ImportJob:
        self.reload_config()
        audit_cfg = self.config.get("ad_audit", {})
        resolved_base = (search_base or audit_cfg.get("search_base") or self.config["ad"]["base_dn"]).strip()
        resolved_stale_days = stale_days if stale_days is not None else int(audit_cfg.get("stale_days", 365))
        exclude_machine_accounts = bool(audit_cfg.get("exclude_machine_accounts", True))

        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="ad_audit",
            target_ou=resolved_base,
        )

        # The audit reads the shared snapshot so its numbers match what the
        # Directory and Duplicate IDs screens are showing. `refresh` re-fetches
        # both directories first, for when freshly measured matters more than
        # consistent with everything else.
        snapshot = (
            self.snapshot_service.refresh(search_base=resolved_base)
            if refresh
            else self.snapshot_service.current_or_refresh(search_base=resolved_base)
        )
        raw_users = snapshot.ad_users
        cloud_sign_in_by_identity = snapshot.sign_in_by_identity()
        cloud_issues = _snapshot_cloud_issues(snapshot)

        users, excluded_count = self._filter_scanned_users(raw_users)

        # Non-person account filter (docs/FUTURE-NON-PERSON-FILTER.md, issue #3).
        non_person_cfg = parse_non_person_config(audit_cfg)
        users, non_person = partition_ad_users(users, non_person_cfg)

        findings, summary = analyze_users(
            users,
            stale_days=resolved_stale_days,
            disabled_ou=audit_cfg.get("disabled_ou", ""),
            exclude_stale_for_disabled=bool(audit_cfg.get("exclude_stale_for_disabled", True)),
            cloud_sign_in_by_identity=cloud_sign_in_by_identity or None,
        )
        summary["USERS_SCANNED"] = len(users) + len(non_person)
        if excluded_count:
            summary["USERS_EXCLUDED"] = excluded_count
        non_person_issues: list[dict[str, str]] = []
        if non_person:
            if non_person_cfg.mode == "report":
                # One NON_PERSON row per excluded account — suppresses other
                # hygiene categories for it (it never entered analyze_users).
                findings.extend(
                    non_person_finding(
                        user,
                        reason=classification.reason,
                        likelihood=classification.likelihood,
                        cloud_sign_in_by_identity=cloud_sign_in_by_identity or None,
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
        if cloud_sign_in_by_identity:
            summary["M365_IDENTITIES_LOADED"] = len(cloud_sign_in_by_identity)
        summary["STALE_THRESHOLD_DAYS"] = resolved_stale_days

        job.rows = findings
        job.summary = summary
        scan_message = (
            f"Scanned {len(users)} user accounts under {resolved_base} "
            f"(stale threshold {resolved_stale_days} days)"
        )
        if excluded_count:
            exclude_ous = audit_cfg.get("exclude_ous", [])
            scan_message += f"; excluded {excluded_count} accounts in {len(exclude_ous)} OU(s)"
        if cloud_sign_in_by_identity:
            scan_message += "; M365 sign-in data included in stale checks"
        if refresh:
            scan_message += "; fresh LDAP + Graph pull (cache bypassed)"
        job.issues = [{"code": "SCAN_COMPLETE", "message": scan_message}, *non_person_issues, *cloud_issues]
        self.audit.save_job(job)
        return job

    def _fresh_cached_scan(
        self, search_base: str, exclude_machine_accounts: bool
    ) -> list[ADUserRecord] | None:
        """Return the cached AD scan when still fresh, without triggering a new scan."""
        key = (search_base, exclude_machine_accounts)
        now = time.monotonic()
        with _SCAN_LOCK:
            hit = _SCAN_CACHE.get(key)
            if hit and hit[0] > now:
                return hit[1]
        return None

    def run_name_lookup(
        self,
        names_text: str,
        *,
        search_base: str | None = None,
        use_scan_cache: bool = True,
    ) -> ImportJob:
        """Read-only paste-name-list lookup (docs/FUTURE-NAME-LOOKUP.md, issue #2)."""
        self.reload_config()
        lookup_cfg = self.config.get("name_lookup", {})
        if not lookup_cfg.get("enabled", True):
            raise ValueError("Name lookup is disabled in config.yaml (name_lookup.enabled)")
        audit_cfg = self.config.get("ad_audit", {})
        resolved_base = (
            search_base
            or lookup_cfg.get("search_base")
            or audit_cfg.get("search_base")
            or self.config["ad"]["base_dn"]
        ).strip()
        exclude_machine_accounts = bool(audit_cfg.get("exclude_machine_accounts", True))

        queries = parse_names_text(
            names_text,
            max_lines=int(lookup_cfg.get("max_lines", 200)),
            max_names_per_line=int(lookup_cfg.get("max_names_per_line", 10)),
        )
        if not queries:
            raise ValueError("No names found in the pasted text")

        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="name_lookup",
            target_ou=resolved_base,
        )

        cached_users = (
            self._fresh_cached_scan(resolved_base, exclude_machine_accounts)
            if use_scan_cache
            else None
        )
        if cached_users is not None:
            # Match in Python over the cached scan — no LDAP round-trips.
            rows, summary = match_queries(queries, cached_users)
            summary["USERS_SCANNED"] = len(cached_users)
            mode_message = (
                f"Matched {len(queries)} name(s) against cached AD scan of "
                f"{len(cached_users)} accounts under {resolved_base}"
            )
        else:
            # Cache stale or bypassed — targeted LDAP lookups per parsed name.
            candidate_limit = int(lookup_cfg.get("candidate_limit", 25))
            rows = []
            with self._ad_client() as client:
                for query in queries:
                    ldap_filter = build_ldap_candidate_filter(
                        query, exclude_machine_accounts=exclude_machine_accounts
                    )
                    candidates = (
                        client.search_user_records(
                            ldap_filter, search_base=resolved_base, limit=candidate_limit
                        )
                        if ldap_filter
                        else []
                    )
                    rows.append(match_query(query, build_match_index(candidates)))
            summary = summarize_rows(rows)
            mode_message = (
                f"Ran {len(queries)} targeted LDAP lookup(s) under {resolved_base} "
                "(no fresh AD scan cache)"
            )

        summary["QUERIES"] = len(queries)
        job.rows = rows
        job.summary = summary
        job.issues = [{"code": "LOOKUP_COMPLETE", "message": mode_message}]
        self.audit.save_job(job)
        return job

    def run_compare(
        self,
        csv_rows: list[SourceRow],
        *,
        source_files: list[str],
        search_base: str | None = None,
        user_type: str = "student",
        refresh: bool = False,
    ) -> ImportJob:
        self.reload_config()
        audit_cfg = self.config.get("ad_audit", {})
        resolved_base = (search_base or audit_cfg.get("search_base") or self.config["ad"]["base_dn"]).strip()
        domain = self.config["domains"][user_type]
        exclude_machine_accounts = bool(audit_cfg.get("exclude_machine_accounts", True))

        job = self.audit.create_job(
            dry_run=False,
            source_files=source_files,
            run_type="ad_compare",
            target_ou=resolved_base,
        )

        scan_ttl = 0 if refresh else int(audit_cfg.get("scan_cache_seconds", 600))
        raw_users = self._scan_users_cached(resolved_base, exclude_machine_accounts, scan_ttl)
        users, _excluded_count = self._filter_scanned_users(raw_users)

        findings, summary = compare_source_to_ad(csv_rows, users, domain=domain)
        job.rows = findings
        job.summary = summary
        compare_note = "fresh LDAP scan (cache bypassed)" if refresh else "LDAP scan may use cache"
        job.issues = [
            {
                "code": "COMPARE_COMPLETE",
                "message": (
                    f"Compared {len(csv_rows)} CSV rows against {len(users)} AD accounts under {resolved_base}; "
                    f"{compare_note}"
                ),
            }
        ]
        self.audit.save_job(job)
        return job
