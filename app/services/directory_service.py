"""Directory browse — one page of the AD scan, filtered and sorted.

Read-only. Composes :class:`AdAuditService` for its TTL scan cache rather than
opening a third independent sweep of the directory, so opening the Users
directory warms the cache the audit and name-lookup paths already share.

See docs/FUTURE-USERS-DIRECTORY.md.
"""
from __future__ import annotations

import csv
import io
from typing import Any

from app.ad.user_record import ADUserRecord, filter_excluded_ous
from app.services.ad_audit_service import AdAuditService
from app.services.snapshot_service import DirectorySnapshot, SnapshotService
from app.transform.directory_filter import (
    unmatched_pasted_ids,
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
from app.transform.people_search import TIER_NAMES
from app.transform.people_search import search as search_people
from app.transform.person_classify import parse_non_person_config, partition_ad_users
from app.services.base import ConfigBackedService

DEFAULT_LIMIT = 100
MAX_LIMIT = 500


#: What a directory CSV contains, in the order the grid shows it.
#:
#: The same columns and the same labels, so a file and the screen it was taken
#: from agree — `test_frontend_wiring.py` asserts the two lists have not
#: drifted. `distinguished_name` is appended because a CSV is for work outside
#: Warden, and the DN is what identifies an account to every other tool that
#: will touch it.
#: The source-CSV layouts, so a directory export can go straight back into
#: Import → Preview instead of being re-shaped by hand.
#:
#: These are the importer's own column names from docs/FIELD-MAPPING.md, not the
#: grid's labels. The grid export answers "what does AD hold"; this one answers
#: "what do I feed back in to fill it", and the two want different headers —
#: which is why filling a missing UCID used to mean a VLOOKUP between them.
#:
#: `UCID` is exported as whatever AD holds, which for the accounts this is aimed
#: at is empty: that is the column the operator fills before re-importing.
IMPORT_LAYOUTS: dict[str, tuple[tuple[str, str], ...]] = {
    "student": (
        ("extension_attribute3", "ID"),
        ("given_name", "FNAME"),
        ("surname", "LNAME"),
        ("extension_attribute9", "UCID"),
        ("mail", "SCHOOL"),
    ),
    "staff": (
        ("extension_attribute3", "ID"),
        ("given_name", "FIRST_NAME"),
        ("surname", "LAST_NAME"),
        ("extension_attribute9", "UCID"),
        ("mail", "EMAIL_ADDRESS"),
    ),
}

EXPORT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("display_name", "Display name"),
    ("sam_account_name", "SAM"),
    ("mail", "Mail"),
    ("user_principal_name", "UPN"),
    ("extension_attribute3", "ID (ext3)"),
    ("extension_attribute9", "UCID (ext9)"),
    ("user_type", "Type"),
    ("ou", "OU"),
    ("enabled", "Enabled"),
    ("last_sign_in", "Last sign-in"),
    ("when_created", "Created"),
    ("distinguished_name", "Distinguished name"),
)


def _csv_value(value: Any) -> str:
    """One cell, written for a spreadsheet rather than for a parser.

    `enabled` is a bool on the row and reads as `True`/`False` through `str()`,
    which is Python leaking into a file someone opens in Excel. Booleans become
    Yes/No; a missing value becomes empty rather than the string "None".
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


class DirectoryService(ConfigBackedService):
    #: Read-only — it has no job to record.
    keeps_audit_log = False

    def __init__(self) -> None:
        self.audit_service = AdAuditService()
        self.snapshot_service = SnapshotService()
        super().__init__()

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
            "snapshot": snapshot.status() if (snapshot := self.snapshot_service.current()) else None,
        }

    def _scan(
        self, search_base: str, refresh: bool
    ) -> tuple[list[ADUserRecord], DirectorySnapshot]:
        """Read the shared snapshot, refreshing both directories when asked."""
        snapshot = (
            self.snapshot_service.refresh(search_base=search_base)
            if refresh
            else self.snapshot_service.current_or_refresh(search_base=search_base)
        )
        return snapshot.ad_users, snapshot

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
        self.snapshot_service.reload_config()
        audit_cfg = self.config.get("ad_audit", {})
        resolved_base = (
            search_base or audit_cfg.get("search_base") or self.config["ad"]["base_dn"]
        ).strip()

        users, snapshot = self._scan(resolved_base, refresh)
        clusters = find_duplicate_ids(
            users,
            exclude_ous=audit_cfg.get("exclude_ous", []) or [],
            snapshot=snapshot,
        )
        return {
            "clusters": clusters,
            "summary": summarize_duplicate_clusters(clusters),
            "scanned_total": len(users),
            "search_base": resolved_base,
            "snapshot": snapshot.status(),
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
        self.snapshot_service.reload_config()
        audit_cfg = self.config.get("ad_audit", {})
        resolved_base = (
            search_base or audit_cfg.get("search_base") or self.config["ad"]["base_dn"]
        ).strip()

        raw_users, snapshot = self._scan(resolved_base, refresh)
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
        all_rows = build_rows(users, rules, snapshot=snapshot)
        matched = filter_rows(all_rows, filters or DirectoryFilters())
        matched = sort_rows(matched, sort, order)

        total = len(matched)
        safe_limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
        safe_offset = max(0, int(offset or 0))
        page = matched[safe_offset : safe_offset + safe_limit]

        return {
            "rows": page,
            "total": total,
            # Which pasted IDs found nobody. Computed over every match rather
            # than the page, because the answer an operator needs — "these four
            # students have no account" — is about the whole list, and paging
            # would otherwise turn it into a different answer per screen.
            "unmatched_ids": unmatched_pasted_ids(matched, (filters or DirectoryFilters()).ids),
            "scanned_total": scanned_total,
            "offset": safe_offset,
            "limit": safe_limit,
            "snapshot": snapshot.status(),
            "search_base": resolved_base,
            "non_person_excluded": non_person_excluded,
            "excluded_ou_count": excluded_ou_count,
            "facets": build_facets(all_rows),
            "ou_dns": ou_dn_index(users),
        }

    def export_rows(
        self,
        *,
        filters: DirectoryFilters | None = None,
        sort: str = DEFAULT_SORT,
        order: str = "asc",
        include_non_person: bool = False,
        include_excluded_ous: bool = False,
        search_base: str | None = None,
    ) -> list[dict[str, Any]]:
        """Every row the filters match, unpaged.

        `list_users` caps a page at ``MAX_LIMIT``, and an export that stopped at
        500 accounts without saying so would be worse than no export at all. So
        this asks for the whole matched set by paging once with a limit of the
        total — the same scan, filter and sort, so a file and the screen it came
        from cannot disagree.

        Never refreshes. An export is a read of what the operator is looking at;
        re-scanning would let the file differ from the grid, and would put a
        full LDAP sweep behind a button that reads as a download.
        """
        first = self.list_users(
            filters=filters,
            sort=sort,
            order=order,
            offset=0,
            limit=MAX_LIMIT,
            include_non_person=include_non_person,
            include_excluded_ous=include_excluded_ous,
            refresh=False,
            search_base=search_base,
        )
        rows = list(first["rows"])
        total = int(first["total"])
        while len(rows) < total:
            page = self.list_users(
                filters=filters,
                sort=sort,
                order=order,
                offset=len(rows),
                limit=MAX_LIMIT,
                include_non_person=include_non_person,
                include_excluded_ous=include_excluded_ous,
                refresh=False,
                search_base=search_base,
            )
            batch = page["rows"]
            if not batch:
                # The scan cache expired mid-export and the set shrank. Stop
                # rather than spin: a short file is recoverable, a hung request
                # holding a worker thread is not.
                break
            rows.extend(batch)
        return rows

    def export_csv(
        self,
        *,
        filters: DirectoryFilters | None = None,
        sort: str = DEFAULT_SORT,
        order: str = "asc",
        include_non_person: bool = False,
        include_excluded_ous: bool = False,
        search_base: str | None = None,
        layout: str = "",
    ) -> str:
        """The matched rows as CSV.

        `layout` empty gives the grid's columns — the file and the screen agree.
        `student` or `staff` gives that source-CSV layout instead, so the file
        can be filled in and handed straight back to Import → Preview.
        """
        rows = self.export_rows(
            filters=filters,
            sort=sort,
            order=order,
            include_non_person=include_non_person,
            include_excluded_ous=include_excluded_ous,
            search_base=search_base,
        )

        columns = IMPORT_LAYOUTS.get(layout, EXPORT_COLUMNS)
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow([label for _, label in columns])
        for row in rows:
            writer.writerow([_csv_value(row.get(key)) for key, _ in columns])
        return buffer.getvalue()


    def find_users(
        self,
        query: str,
        *,
        limit: int = 25,
        include_excluded_ous: bool = False,
    ) -> dict[str, Any]:
        """Look one person up in the snapshot. No LDAP, no Graph, no round trip.

        The lookup path this replaces opened a fresh LDAPS bind and then asked
        Microsoft Graph, on every debounced keystroke. Everything it needs is
        already in the snapshot the Users workspace reads, so this reads that
        instead and the search stops costing a network call.

        Two things it will not do:

        * **it never refreshes.** A keystroke must not be able to trigger a
          two-directory fetch. If there is no snapshot this returns nothing and
          says so, and the caller decides whether to offer a live search or a
          refresh — both are the operator's call to make, not this method's;
        * **it never reports account state.** The rows carry identity and
          location, not `enabled`. A snapshot is a dated observation, and
          whether an account is disabled *now* is a question only a live read
          answers. See the note at the top of `snapshot_service`.
        """
        self.reload_config()
        self.snapshot_service.reload_config()
        snapshot = self.snapshot_service.current()
        if snapshot is None:
            return {
                "matches": [],
                "count": 0,
                "total": 0,
                "excluded_count": 0,
                "truncated": False,
                "snapshot": None,
            }

        audit_cfg = self.config.get("ad_audit", {})
        # The same exclusions browse honours. Not a new judgement — the existing
        # one, applied consistently, and it matters: 63% of accounts sit in the
        # excluded DISABLED OU, so without this most results are tombstones.
        exclude_ous = audit_cfg.get("exclude_ous", []) or []

        accounts, tiers, total, excluded_count = search_people(
            snapshot.search_index(),
            query,
            limit=limit,
            exclude_ous=exclude_ous,
            include_excluded_ous=include_excluded_ous,
        )

        matches = []
        for account, tier in zip(accounts, tiers):
            row = account.as_row()
            # Why this row is here, so a caller can group or explain results —
            # "campus id ending" reads very differently from "contains".
            row["matched_on"] = TIER_NAMES.get(tier, "")
            matches.append(row)

        return {
            "matches": matches,
            "count": len(matches),
            "total": total,
            "excluded_count": excluded_count,
            "truncated": total > len(matches),
            "snapshot": snapshot.status(),
        }


def build_filters(**kwargs: Any) -> DirectoryFilters:
    """Route-facing helper so the API layer never constructs filters by hand."""
    return normalize_filters(**kwargs)
