"""Directory browse — one page of the AD scan, filtered and sorted.

Read-only. Composes :class:`AdAuditService` for its TTL scan cache rather than
opening a third independent sweep of the directory, so opening the Users
directory warms the cache the audit and name-lookup paths already share.

See docs/FUTURE-USERS-DIRECTORY.md.
"""

from __future__ import annotations

from typing import Any

from app.ad.user_record import ADUserRecord, filter_excluded_ous
from app.config import load_yaml_config, project_root
from app.services.ad_audit_service import AdAuditService, cached_scan_age_seconds
from app.transform.directory_filter import (
    DEFAULT_SORT,
    DirectoryFilters,
    UserTypeRules,
    build_facets,
    build_rows,
    filter_rows,
    normalize_filters,
    ou_dn_index,
    sort_rows,
)
from app.transform.duplicate_ids import find_duplicate_ids, summarize_duplicate_clusters
from app.transform.person_classify import parse_non_person_config, partition_ad_users

DEFAULT_LIMIT = 100
MAX_LIMIT = 500


class DirectoryService:
    def __init__(self) -> None:
        self.audit_service = AdAuditService()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")

    def _user_type_rules(self) -> UserTypeRules:
        ous = self.config.get("ous") or {}
        ext1 = (self.config.get("defaults") or {}).get("extension_attribute1") or {}
        student_label = str(ext1.get("student") or "Student").strip().casefold()
        staff_label = str(ext1.get("staff") or "Staff").strip().casefold()
        return UserTypeRules(
            student_ou=str(ous.get("student") or ""),
            staff_ou=str(ous.get("staff") or ""),
            student_ext1=(student_label,) if student_label else ("student",),
            staff_ext1=(staff_label,) if staff_label else ("staff",),
        )

    def get_config_summary(self) -> dict[str, Any]:
        """Toolbar defaults — resolved before any scan runs."""
        audit_cfg = self.config.get("ad_audit", {})
        base_dn = (self.config.get("ad", {}).get("base_dn") or "").strip()
        search_base = (audit_cfg.get("search_base") or base_dn).strip()
        return {
            "search_base": search_base,
            "stale_days": int(audit_cfg.get("stale_days", 365)),
            "scan_cache_seconds": int(audit_cfg.get("scan_cache_seconds", 600)),
            "exclude_ous": list(audit_cfg.get("exclude_ous", []) or []),
            "non_person_enabled": bool((audit_cfg.get("non_person") or {}).get("enabled", False)),
            "cache_age_seconds": cached_scan_age_seconds(
                search_base, bool(audit_cfg.get("exclude_machine_accounts", True))
            ),
        }

    def _scan(
        self, search_base: str, exclude_machine_accounts: bool, ttl: int
    ) -> tuple[list[ADUserRecord], bool, int]:
        """Return (users, served_from_cache, cache_age_seconds)."""
        age_before = cached_scan_age_seconds(search_base, exclude_machine_accounts)
        cached = age_before is not None and ttl > 0
        users = self.audit_service.cached_user_scan(search_base, exclude_machine_accounts, ttl)
        return users, cached, age_before if cached else 0

    def duplicate_ids(
        self,
        *,
        refresh: bool = False,
        search_base: str | None = None,
    ) -> dict[str, Any]:
        """Every campus ID in the domain held by more than one account.

        Reuses the shared scan cache, so this is close to free once the Users
        directory or an audit has run. Excluded OUs are annotated, never
        filtered — a live account duplicated by a hidden one is the case worth
        finding, and hiding half of it would defeat the purpose.
        """
        self.reload_config()
        self.audit_service.reload_config()
        audit_cfg = self.config.get("ad_audit", {})
        resolved_base = (
            search_base or audit_cfg.get("search_base") or self.config["ad"]["base_dn"]
        ).strip()
        exclude_machine_accounts = bool(audit_cfg.get("exclude_machine_accounts", True))
        ttl = 0 if refresh else int(audit_cfg.get("scan_cache_seconds", 600))

        users, cached, cache_age = self._scan(resolved_base, exclude_machine_accounts, ttl)
        clusters = find_duplicate_ids(users, exclude_ous=audit_cfg.get("exclude_ous", []) or [])
        return {
            "clusters": clusters,
            "summary": summarize_duplicate_clusters(clusters),
            "scanned_total": len(users),
            "search_base": resolved_base,
            "cached": cached,
            "cache_age_seconds": cache_age,
        }

    def list_users(
        self,
        *,
        filters: DirectoryFilters | None = None,
        sort: str = DEFAULT_SORT,
        order: str = "asc",
        offset: int = 0,
        limit: int = DEFAULT_LIMIT,
        include_non_person: bool = False,
        include_excluded_ous: bool = False,
        refresh: bool = False,
        search_base: str | None = None,
    ) -> dict[str, Any]:
        self.reload_config()
        self.audit_service.reload_config()
        audit_cfg = self.config.get("ad_audit", {})
        resolved_base = (
            search_base or audit_cfg.get("search_base") or self.config["ad"]["base_dn"]
        ).strip()
        exclude_machine_accounts = bool(audit_cfg.get("exclude_machine_accounts", True))
        ttl = 0 if refresh else int(audit_cfg.get("scan_cache_seconds", 600))

        raw_users, cached, cache_age = self._scan(resolved_base, exclude_machine_accounts, ttl)
        scanned_total = len(raw_users)

        # `ad_audit.exclude_ous` already hides OUs an operator should not be
        # working in; honor it here so browse and audit cannot disagree. The
        # DISABLED OU is normally in that list, so browsing for disabled
        # accounts needs the override — hence the toggle rather than a hard rule.
        users = raw_users
        excluded_ou_count = 0
        if not include_excluded_ous:
            users = filter_excluded_ous(list(raw_users), audit_cfg.get("exclude_ous", []) or [])
            excluded_ou_count = scanned_total - len(users)

        non_person_excluded = 0
        if not include_non_person:
            non_person_cfg = parse_non_person_config(audit_cfg)
            users, non_person = partition_ad_users(list(users), non_person_cfg)
            non_person_excluded = len(non_person)

        rules = self._user_type_rules()
        all_rows = build_rows(users, rules)
        matched = filter_rows(all_rows, filters or DirectoryFilters())
        matched = sort_rows(matched, sort, order)

        total = len(matched)
        safe_limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
        safe_offset = max(0, int(offset or 0))
        page = matched[safe_offset : safe_offset + safe_limit]

        return {
            "rows": page,
            "total": total,
            "scanned_total": scanned_total,
            "offset": safe_offset,
            "limit": safe_limit,
            "cached": cached,
            "cache_age_seconds": cache_age,
            "search_base": resolved_base,
            "non_person_excluded": non_person_excluded,
            "excluded_ou_count": excluded_ou_count,
            "facets": build_facets(all_rows),
            "ou_dns": ou_dn_index(users),
        }


def build_filters(**kwargs: Any) -> DirectoryFilters:
    """Route-facing helper so the API layer never constructs filters by hand."""
    return normalize_filters(**kwargs)
