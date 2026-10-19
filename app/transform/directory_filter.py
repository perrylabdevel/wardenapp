"""Directory browse — row shaping, filtering, sorting, and facets.

Pure logic over an already-fetched AD scan (``list[ADUserRecord]``), so the whole
filter surface is testable without LDAP. ``DirectoryService`` owns the config,
the scan cache, and paging; everything here is a plain transform.

See docs/FUTURE-USERS-DIRECTORY.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from app.ad.user_record import ADUserRecord, is_under_ou, ou_from_dn
from app.transform.people_search import id_digits

#: Sortable column keys. Anything outside this set falls back to display name,
#: so a hand-edited query string cannot sort on an attribute we never return.
SORT_KEYS: frozenset[str] = frozenset(
    {
        "display_name",
        "sam_account_name",
        "user_principal_name",
        "mail",
        "extension_attribute3",
        "extension_attribute9",
        "user_type",
        "ou",
        "enabled",
        "last_logon",
        "last_sign_in",
        "when_created",
    }
)

DEFAULT_SORT = "display_name"

STATUS_VALUES: frozenset[str] = frozenset({"all", "enabled", "disabled"})
USER_TYPE_VALUES: frozenset[str] = frozenset({"all", "student", "staff", "other"})
#: Each "missing" choice and the row field it means. The keys are the filter's
#: accepted values; a value outside them is normalized away before it gets here.
_MISSING_FIELDS: dict[str, str] = {
    "mail": "mail",
    "id": "extension_attribute3",
    "ucid": "extension_attribute9",
}

MISSING_VALUES: frozenset[str] = frozenset({"", *_MISSING_FIELDS})

#: Fields the free-text box searches. Substring, case-insensitive — deliberately
#: broader than ``ADClient.search_users``, which matches identifiers exactly and
#: so returns nothing for a partial student ID.
_SEARCH_FIELDS = (
    "display_name",
    "sam_account_name",
    "user_principal_name",
    "mail",
    "extension_attribute3",
    "extension_attribute9",
)


@dataclass(frozen=True)
class DirectoryFilters:
    q: str = ""
    status: str = "all"
    user_type: str = "all"
    ou: str = ""
    stale_days: int | None = None
    missing: str = ""
    #: Campus IDs pasted by the operator. When set, the grid shows exactly the
    #: accounts carrying them and nothing else — so a list out of a mail can be
    #: worked with the same selection, actions and export as any other view.
    ids: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return (
            not self.q
            and self.status == "all"
            and self.user_type == "all"
            and not self.ou
            and self.stale_days is None
            and not self.missing
            and not self.ids
        )


@dataclass(frozen=True)
class UserTypeRules:
    """How to label an account student / staff / other."""

    student_ou: str = ""
    staff_ou: str = ""
    student_ext1: tuple[str, ...] = ("student",)
    staff_ext1: tuple[str, ...] = ("staff",)


def infer_user_type(user: ADUserRecord, rules: UserTypeRules) -> str:
    """Label an account from extensionAttribute1, falling back to its OU.

    Mirrors ``UserEditorService._infer_user_type`` with one deliberate
    difference: that method defaults to "student" because it is priming a create
    form and needs *some* answer. A browse column must not invent a type, so
    unknown accounts are labelled "other" and stay findable under that filter.
    """
    ext1 = (user.extension_attribute1 or "").strip().casefold()
    if ext1:
        if ext1 in rules.staff_ext1:
            return "staff"
        if ext1 in rules.student_ext1:
            return "student"
    if rules.staff_ou and is_under_ou(user.dn, rules.staff_ou):
        return "staff"
    if rules.student_ou and is_under_ou(user.dn, rules.student_ou):
        return "student"
    return "other"


def _iso(value: Any) -> str:
    return value.isoformat() if value is not None else ""


def build_rows(
    users: list[ADUserRecord],
    rules: UserTypeRules,
    *,
    snapshot: Any | None = None,
) -> list[dict[str, Any]]:
    """Shape scan records into grid rows (the API response shape).

    With a snapshot, last sign-in is whichever of AD and M365 is later.
    lastLogonTimestamp alone only moves on an on-prem authentication and
    replicates lazily, so an account whose owner lives in Outlook Web and Teams
    reads as long-dead — which is exactly the account a stale filter then
    offers up for disabling.
    """
    rows: list[dict[str, Any]] = []
    for user in users:
        sign_in = snapshot.sign_in_for(user) if snapshot is not None else None
        rows.append(
            {
                "distinguished_name": user.dn,
                "display_name": user.display_name,
                # Carried for the import-shaped export, which needs the parts
                # rather than the assembled display name: splitting "Mary Anne
                # Van Dyke" back into a given name and a surname is guesswork,
                # and AD already knows the answer.
                "given_name": user.given_name,
                "surname": user.surname,
                "sam_account_name": user.sam_account_name,
                "user_principal_name": user.user_principal_name,
                "mail": user.mail,
                "extension_attribute3": user.extension_attribute3,
                "extension_attribute9": user.extension_attribute9,
                "extension_attribute1": user.extension_attribute1,
                "user_type": infer_user_type(user, rules),
                "ou": user.ou or ou_from_dn(user.dn),
                "enabled": user.enabled,
                # AD-only, kept for callers and columns that specifically mean
                # "when did this account last authenticate on-prem".
                "last_logon": _iso(user.last_logon),
                "last_logon_days": user.days_since_logon,
                "last_sign_in": _iso(sign_in.at) if sign_in else _iso(user.last_logon),
                "last_sign_in_days": sign_in.days if sign_in else user.days_since_logon,
                "last_sign_in_state": (
                    sign_in.state
                    if sign_in
                    else ("seen" if user.last_logon else "never")
                ),
                "last_sign_in_source": (
                    sign_in.source if sign_in else ("ad" if user.last_logon else "")
                ),
                "when_created": _iso(user.when_created),
                "created_days": user.days_since_created,
            }
        )
    return rows


def _matches(row: dict[str, Any], filters: DirectoryFilters) -> bool:
    if filters.status == "enabled" and not row["enabled"]:
        return False
    if filters.status == "disabled" and row["enabled"]:
        return False

    if filters.user_type != "all" and row["user_type"] != filters.user_type:
        return False

    if filters.ou and not is_under_ou(row["distinguished_name"], filters.ou):
        return False

    if filters.stale_days is not None:
        days = row["last_sign_in_days"]
        # Never signed in counts as stale — otherwise the accounts most worth
        # finding are the ones the filter silently drops.
        if days is not None and days < filters.stale_days:
            return False

    # Stripped, not merely truthy: AD hands back an attribute holding a single
    # space as readily as an empty one, and an account carrying that is exactly
    # as unfilled as one carrying nothing — it just used to hide from the filter
    # meant to find it.
    if filters.missing and str(row.get(_MISSING_FIELDS[filters.missing]) or "").strip():
        return False

    if filters.ids and not _matches_pasted_id(row, filters.ids):
        return False

    if filters.q:
        needle = filters.q.casefold()
        if not any(needle in str(row[field] or "").casefold() for field in _SEARCH_FIELDS):
            return False

    return True


def _matches_pasted_id(row: dict[str, Any], wanted: tuple[str, ...]) -> bool:
    """Whether this account carries one of the pasted campus IDs.

    Compared through `id_digits`, so `V00192594` off an email matches the same
    person whether AD stores the V-form or the bare digits — the two spellings
    are both in use, and a paste should not have to know which.
    """
    campus_id = str(row.get("extension_attribute3") or "").strip().upper()
    if not campus_id:
        return False
    if campus_id in wanted:
        return True
    digits = id_digits(campus_id)
    return bool(digits) and digits in {id_digits(value) or value for value in wanted}


def normalize_pasted_ids(values: Iterable[str]) -> tuple[str, ...]:
    """Deduplicated, upper-cased campus IDs, in the order they were pasted."""
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        campus_id = str(value or "").strip().upper()
        if not campus_id or campus_id in seen:
            continue
        seen.add(campus_id)
        ordered.append(campus_id)
    return tuple(ordered)


def unmatched_pasted_ids(
    matched: list[dict[str, Any]], wanted: tuple[str, ...]
) -> list[str]:
    """The pasted IDs no matched row carries, in the order they were pasted.

    Reported rather than left to be noticed: an ID that found nobody and an ID
    that was never pasted look identical in a grid, and the first is the one
    that means a student has no account at all.
    """
    if not wanted:
        return []
    present: set[str] = set()
    for row in matched:
        campus_id = str(row.get("extension_attribute3") or "").strip().upper()
        if not campus_id:
            continue
        present.add(campus_id)
        digits = id_digits(campus_id)
        if digits:
            present.add(digits)
    return [
        value for value in wanted
        if value not in present and (id_digits(value) or value) not in present
    ]


def filter_rows(rows: list[dict[str, Any]], filters: DirectoryFilters) -> list[dict[str, Any]]:
    if filters.is_empty:
        return list(rows)
    return [row for row in rows if _matches(row, filters)]


def sort_rows(rows: list[dict[str, Any]], sort_key: str, order: str) -> list[dict[str, Any]]:
    key = sort_key if sort_key in SORT_KEYS else DEFAULT_SORT
    reverse = str(order or "asc").strip().casefold() == "desc"

    def is_blank(row: dict[str, Any]) -> bool:
        value = row.get(key)
        return value is None or (isinstance(value, str) and not value)

    def sort_value(row: dict[str, Any]) -> Any:
        value = row.get(key)
        if isinstance(value, bool):
            return not value
        return str(value).casefold()

    # Blanks are held out of the sort and appended, so they stay last in both
    # directions — a column of empty mail addresses at the top of a descending
    # sort is never what was meant.
    populated = [row for row in rows if not is_blank(row)]
    blanks = [row for row in rows if is_blank(row)]
    return sorted(populated, key=sort_value, reverse=reverse) + blanks


def build_facets(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Distinct OU / user-type values with counts, for the filter dropdowns.

    Built from the *unfiltered* row set so choosing one filter never empties the
    other dropdown.
    """
    ou_counts: dict[str, int] = {}
    type_counts: dict[str, int] = {}
    for row in rows:
        ou_counts[row["ou"]] = ou_counts.get(row["ou"], 0) + 1
        type_counts[row["user_type"]] = type_counts.get(row["user_type"], 0) + 1

    def as_list(counts: dict[str, int]) -> list[dict[str, Any]]:
        return [
            {"value": value, "count": count}
            for value, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
            if value
        ]

    return {"ou": as_list(ou_counts), "user_type": as_list(type_counts)}


def ou_dn_index(users: list[ADUserRecord]) -> dict[str, str]:
    """Map the readable OU label shown in the grid back to a filterable OU DN."""
    index: dict[str, str] = {}
    for user in users:
        label = user.ou or ou_from_dn(user.dn)
        if not label or label in index:
            continue
        parts = [piece.strip() for piece in user.dn.split(",")]
        ou_start = next((i for i, piece in enumerate(parts) if piece.upper().startswith("OU=")), None)
        if ou_start is not None:
            index[label] = ",".join(parts[ou_start:])
    return index


def normalize_filters(
    *,
    q: str = "",
    status: str = "all",
    user_type: str = "all",
    ou: str = "",
    stale_days: int | None = None,
    missing: str = "",
    ids: Iterable[str] = (),
) -> DirectoryFilters:
    """Coerce query-string input into a valid filter set (unknown values → 'all')."""
    status_value = str(status or "all").strip().casefold()
    type_value = str(user_type or "all").strip().casefold()
    missing_value = str(missing or "").strip().casefold()
    return DirectoryFilters(
        q=str(q or "").strip(),
        status=status_value if status_value in STATUS_VALUES else "all",
        user_type=type_value if type_value in USER_TYPE_VALUES else "all",
        ou=str(ou or "").strip(),
        stale_days=stale_days if stale_days is not None and stale_days >= 0 else None,
        missing=missing_value if missing_value in MISSING_VALUES else "",
        ids=normalize_pasted_ids(ids),
    )
