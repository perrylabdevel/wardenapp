"""Turn a roster of campus IDs into rows a license batch can act on.

The list that arrives is whatever a department exported: a spreadsheet saved as
CSV, the same thing saved as tab-separated, or an ID per line pasted out of an
email. All three name the same thing — `extensionAttribute3`, the campus ID that
is already this app's primary dedup key — so the parsing here is deliberately
forgiving about everything except that column.

Nothing in this module talks to a directory. It decides which IDs were asked
for; `app.services.license_service` decides who they are and what they hold.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

#: Header names that mean "the campus ID" in the exports seen so far.
#:
#: Ordered: the first hit wins, so an export carrying both `ID` and `UCID` is
#: read as the former. That distinction matters — UCID is extensionAttribute9,
#: a different number for the same person, and licensing the wrong column would
#: silently license nobody.
_ID_HEADERS = (
    "id",
    "student id",
    "student_id",
    "studentid",
    "campus id",
    "campus_id",
    "id number",
    "id_number",
    "employee id",
    "employee_id",
    "emplid",
    "extensionattribute3",
)

_NAME_HEADERS = ("full name", "fullname", "name", "display name", "displayname")
_FIRST_HEADERS = ("first name", "first_name", "firstname", "given name", "givenname")
_LAST_HEADERS = ("last name", "last_name", "lastname", "surname")
_TYPE_HEADERS = ("type", "user type", "user_type", "category", "program")

#: A campus ID is digits, or a `V` followed by digits.
#:
#: Both forms are live at MVSU and neither is being retired: the student
#: identity pilot's allowlist in config.yaml carries `V00191090` and `202354414`
#: side by side. A digits-only rule rejected every V-form ID in a roster with a
#: message that read as though the roster were wrong.
#:
#: Kept loose on length — student and employee IDs differ — and strict on shape,
#: so a stray "Total: 3" line is not read as an ID.
_ID_PATTERN = re.compile(r"^V?\d{4,15}$", re.IGNORECASE)


def normalize_campus_id(value: str) -> str:
    """`v00189207` → `V00189207`; digits unchanged.

    Case-folding the prefix is what makes two spellings of one ID collapse in
    the duplicate check. It is not needed for the directory lookup — AD matches
    `extensionAttribute3` case-insensitively — but a roster listing the same
    person as `V00…` and `v00…` should be one row, not two.
    """
    text = str(value or "").strip()
    return text.upper() if text[:1].lower() == "v" else text


def _normalize_header(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().strip("﻿").casefold())


def _sniff_delimiter(text: str) -> str:
    """Comma or tab, decided by the header line rather than by guessing.

    A spreadsheet pasted into a text box arrives tab-separated and saved from
    the same spreadsheet arrives comma-separated; both are "a CSV" to the person
    sending it. `csv.Sniffer` throws on a single-column file, which a bare list
    of IDs is, so this stays simple and never raises.
    """
    first_line = (text.splitlines() or [""])[0]
    if first_line.count("\t") > first_line.count(","):
        return "\t"
    if "," in first_line:
        return ","
    if ";" in first_line:
        return ";"
    return ","


def _column_index(headers: list[str], candidates: tuple[str, ...]) -> int:
    for candidate in candidates:
        for index, header in enumerate(headers):
            if header == candidate:
                return index
    return -1


def parse_license_roster(text: str, *, max_rows: int = 2000) -> dict[str, Any]:
    """Read a roster into `{rows, issues, id_column, delimiter}`.

    Every input line comes back as a row — including the ones that carry no
    usable ID. A line silently dropped here is a person who never gets a
    license and never appears in a report, which is the failure mode this whole
    feature is supposed to remove rather than introduce.
    """
    raw = (text or "").strip("﻿")
    if not raw.strip():
        raise ValueError("The roster is empty.")

    delimiter = _sniff_delimiter(raw)
    reader = csv.reader(io.StringIO(raw), delimiter=delimiter)
    records = [row for row in reader if any(str(cell).strip() for cell in row)]
    if not records:
        raise ValueError("The roster has no usable lines.")

    headers = [_normalize_header(cell) for cell in records[0]]
    id_index = _column_index(headers, _ID_HEADERS)
    has_header = id_index >= 0
    if not has_header:
        # No header row Warden recognises. A single column of digits is a list
        # of IDs and is accepted as one; anything else is refused by name, so
        # the operator knows which column to label rather than guessing why
        # nothing matched.
        first_cells = [str(row[0]).strip() for row in records if row]
        if all(_ID_PATTERN.match(cell) for cell in first_cells):
            id_index = 0
            headers = []
        else:
            raise ValueError(
                "No ID column found. Add a header row with a column named 'ID' "
                "(or Student ID / Campus ID / extensionAttribute3), or paste one campus ID "
                "per line."
            )

    name_index = _column_index(headers, _NAME_HEADERS) if headers else -1
    first_index = _column_index(headers, _FIRST_HEADERS) if headers else -1
    last_index = _column_index(headers, _LAST_HEADERS) if headers else -1
    type_index = _column_index(headers, _TYPE_HEADERS) if headers else -1

    body = records[1:] if headers else records
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    seen: dict[str, int] = {}

    def cell(record: list[str], index: int) -> str:
        if index < 0 or index >= len(record):
            return ""
        return str(record[index]).strip()

    for line_number, record in enumerate(body, start=2 if headers else 1):
        campus_id = normalize_campus_id(cell(record, id_index))
        given = cell(record, first_index)
        surname = cell(record, last_index)
        display = cell(record, name_index) or " ".join(part for part in (given, surname) if part)
        row: dict[str, Any] = {
            "line_number": line_number,
            "extension_attribute3": campus_id,
            "display_name": display,
            "given_name": given,
            "surname": surname,
            "roster_type": cell(record, type_index),
        }

        if not campus_id:
            row.update(status="NO_ID", details="This line carries no campus ID.")
            rows.append(row)
            continue
        if not _ID_PATTERN.match(campus_id):
            row.update(
                status="INVALID_ID",
                details=(
                    f"'{campus_id}' is not a campus ID — expected 4 to 15 digits, "
                    "with or without a leading V (202145017 or V00189207)."
                ),
            )
            rows.append(row)
            continue
        if campus_id in seen:
            # Reported rather than dropped: a roster with the same ID twice is
            # usually two source lists merged, and the operator should see that
            # rather than a silently shorter batch.
            row.update(
                status="DUPLICATE",
                details=f"Already listed on line {seen[campus_id]}.",
            )
            rows.append(row)
            continue

        seen[campus_id] = line_number
        row.update(status="PENDING", details="")
        rows.append(row)

    resolvable = [row for row in rows if row["status"] == "PENDING"]
    if not resolvable:
        raise ValueError("No usable campus IDs were found in the roster.")
    if len(resolvable) > max_rows:
        raise ValueError(
            f"The roster holds {len(resolvable)} IDs and the cap is {max_rows} "
            "(licensing.roster_max). Split it and run the parts."
        )

    duplicates = sum(1 for row in rows if row["status"] == "DUPLICATE")
    if duplicates:
        issues.append(
            {
                "code": "ROSTER_DUPLICATE_IDS",
                "message": f"{duplicates} line(s) repeat an ID already in the list.",
            }
        )
    unusable = sum(1 for row in rows if row["status"] in {"NO_ID", "INVALID_ID"})
    if unusable:
        issues.append(
            {
                "code": "ROSTER_UNUSABLE_LINES",
                "message": f"{unusable} line(s) carry no usable campus ID.",
            }
        )

    return {
        "rows": rows,
        "issues": issues,
        "id_column": (headers[id_index] if headers else "(single column)"),
        "delimiter": "tab" if delimiter == "\t" else delimiter,
        "unique_ids": len(seen),
    }


#: Friendly names for the education SKUs, keyed by part number.
#:
#: Convenience only — the tenant's own subscription list is authoritative, and a
#: part number missing from here is shown as itself rather than hidden. Graph
#: returns `skuPartNumber`, which is what a licensing page never calls it:
#: "ENTERPRISEPACKPLUS_STUUSEBNFT" and "Office 365 A3 for students use benefit"
#: are the same product, and only one of them appears in the email asking for it.
SKU_FRIENDLY_NAMES: dict[str, str] = {
    "STANDARDWOFFPACK_STUDENT": "Office 365 A1 for students",
    "STANDARDWOFFPACK_FACULTY": "Office 365 A1 for faculty",
    "STANDARDWOFFPACK_IW_STUDENT": "Office 365 A1 Plus for students",
    "STANDARDWOFFPACK_IW_FACULTY": "Office 365 A1 Plus for faculty",
    "ENTERPRISEPACKPLUS_STUDENT": "Office 365 A3 for students",
    "ENTERPRISEPACKPLUS_STUUSEBNFT": "Office 365 A3 for students use benefit",
    "ENTERPRISEPACKPLUS_FACULTY": "Office 365 A3 for faculty",
    "ENTERPRISEPREMIUM_STUDENT": "Office 365 A5 for students",
    "ENTERPRISEPREMIUM_STUUSEBNFT": "Office 365 A5 for students use benefit",
    "ENTERPRISEPREMIUM_FACULTY": "Office 365 A5 for faculty",
    "M365EDU_A1_STUDENT": "Microsoft 365 A1 for students",
    "M365EDU_A1_FACULTY": "Microsoft 365 A1 for faculty",
    "M365EDU_A3_STUDENT": "Microsoft 365 A3 for students",
    "M365EDU_A3_STUUSEBNFT": "Microsoft 365 A3 for students use benefit",
    "M365EDU_A3_FACULTY": "Microsoft 365 A3 for faculty",
    "M365EDU_A5_STUDENT": "Microsoft 365 A5 for students",
    "M365EDU_A5_STUUSEBNFT": "Microsoft 365 A5 for students use benefit",
    "M365EDU_A5_FACULTY": "Microsoft 365 A5 for faculty",
    "TEAMS_EXPLORATORY": "Microsoft Teams Exploratory",
    "POWER_BI_STANDARD": "Power BI (free)",
}


def describe_skus(subscribed_skus: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tenant's subscriptions, as something an operator can choose from.

    Seat counts are part of the answer, not decoration: assigning a license the
    tenant has no seats left for fails per user, and seeing "0 available" before
    the run is the difference between a decision and a batch of failures.
    """
    described: list[dict[str, Any]] = []
    for sku in subscribed_skus:
        part = str(sku.get("skuPartNumber") or "").strip()
        prepaid = sku.get("prepaidUnits") or {}
        enabled = int(prepaid.get("enabled") or 0)
        consumed = int(sku.get("consumedUnits") or 0)
        described.append(
            {
                "sku_id": str(sku.get("skuId") or ""),
                "part_number": part,
                "name": SKU_FRIENDLY_NAMES.get(part.upper(), part),
                "enabled_units": enabled,
                "consumed_units": consumed,
                "available_units": enabled - consumed,
                "warning_units": int(prepaid.get("warning") or 0),
                "suspended_units": int(prepaid.get("suspended") or 0),
                "capability_status": str(sku.get("capabilityStatus") or ""),
            }
        )
    described.sort(key=lambda item: (item["name"].casefold(), item["part_number"]))
    return described


def find_sku(described: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
    """Match a SKU by id, part number, or friendly name — whichever was sent.

    The UI sends an id. A script, or an operator typing what the licensing page
    calls it, sends one of the other two, and refusing those would be pedantry.
    """
    text = str(wanted or "").strip()
    if not text:
        return None
    lowered = text.casefold()
    for sku in described:
        if sku["sku_id"].casefold() == lowered:
            return sku
    for sku in described:
        if sku["part_number"].casefold() == lowered:
            return sku
    for sku in described:
        if sku["name"].casefold() == lowered:
            return sku
    return None


def summarize_license_rows(rows: list[dict[str, Any]], *, sku: dict[str, Any] | None = None) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for row in rows:
        key = str(row.get("status") or "UNKNOWN")
        summary[key] = summary.get(key, 0) + 1
    summary["ROSTER_ROWS"] = len(rows)
    if sku:
        summary["SEATS_AVAILABLE"] = sku["available_units"]
    return summary


# ---------------------------------------------------------------------------
# Mutually exclusive service plans
# ---------------------------------------------------------------------------

#: Graph refuses a license whose service plans clash with one the user already
#: holds, and names the plans by GUID:
#:
#:     Request_BadRequest: License assignment failed because service plans
#:     0a4983bb-…,63038b2c-… are mutually exclusive
#:
#: Which is true and unusable. Microsoft does not publish the exclusivity table
#: anywhere Graph can read, so Warden cannot predict the clash from the SKUs
#: alone — but every subscription lists its own service plans, so the GUIDs in
#: the message can be turned back into the licenses they belong to.
_EXCLUSIVE_PLANS_PATTERN = re.compile(
    r"service plans?\s+([0-9a-f-]{36}(?:\s*,\s*[0-9a-f-]{36})*)\s+are mutually exclusive",
    re.IGNORECASE,
)


def service_plan_owners(
    plan_ids: list[str],
    subscribed_skus: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Map service plan GUIDs back to the subscriptions that contain them."""
    wanted = {plan.strip().lower() for plan in plan_ids if plan.strip()}
    owners: dict[str, list[str]] = {plan: [] for plan in wanted}
    for sku in subscribed_skus:
        part = str(sku.get("skuPartNumber") or "")
        name = SKU_FRIENDLY_NAMES.get(part.upper(), part)
        for plan in sku.get("servicePlans") or []:
            plan_id = str((plan or {}).get("servicePlanId") or "").lower()
            if plan_id in wanted and name not in owners[plan_id]:
                owners[plan_id].append(name)
    return owners


def explain_license_conflict(
    message: str,
    *,
    subscribed_skus: list[dict[str, Any]],
    held: list[dict[str, Any]] | None = None,
    target_name: str = "",
) -> str:
    """Name the license behind a mutually-exclusive-service-plans refusal.

    `held` is the user's `licenseAssignmentStates`, which is what makes the
    answer actionable rather than merely informative: a conflicting license
    assigned by a group cannot be removed on the user at all, and saying so is
    the difference between "clear this" and "change their group".
    """
    text = str(message or "")
    match = _EXCLUSIVE_PLANS_PATTERN.search(text)
    if not match:
        return text

    plan_ids = [plan.strip() for plan in match.group(1).split(",")]
    owners = service_plan_owners(plan_ids, subscribed_skus)
    names: list[str] = []
    for plan_id in plan_ids:
        for name in owners.get(plan_id.lower(), []):
            if name not in names and name != target_name:
                names.append(name)

    by_sku = {
        str(state.get("skuId") or "").lower(): state
        for state in (held or [])
    }
    blocking: list[str] = []
    for sku in subscribed_skus:
        part = str(sku.get("skuPartNumber") or "")
        name = SKU_FRIENDLY_NAMES.get(part.upper(), part)
        if name not in names:
            continue
        state = by_sku.get(str(sku.get("skuId") or "").lower())
        if state is None:
            continue
        group = str(state.get("assignedByGroup") or "").strip()
        blocking.append(
            f"{name} (assigned by group {group})" if group else f"{name} (assigned directly)"
        )

    detail = (
        f"{target_name or 'This license'} cannot be added while the account holds "
        + ", ".join(blocking or names or ["another license"])
        + ": they contain service plans Microsoft treats as mutually exclusive."
    )
    if any("group" in item for item in blocking):
        detail += (
            " A license inherited from a group cannot be removed on the user — the account has "
            "to leave that group, or stop matching its membership rule."
        )
    elif blocking:
        detail += " Re-run with Replace conflicting license to swap them in one call."
    return f"{detail} Original error: {text}"


# ---------------------------------------------------------------------------
# Dynamic group membership rules
# ---------------------------------------------------------------------------

#: The shape of rule this can read: one attribute compared to one literal.
#:
#: Deliberately not a rule engine. Membership of a dynamic group cannot be
#: changed through any API, so the only lever is the attribute the rule reads —
#: and for that to be actionable Warden has to be *certain* which attribute and
#: which value. A compound rule is reported unparsed rather than guessed at,
#: because writing the wrong attribute moves somebody into the wrong licence.
_RULE_CLAUSE = re.compile(
    r"""\(?\s*user\.(?P<attribute>[A-Za-z0-9_]+)\s+
        -(?P<operator>eq|ne|contains|startsWith|match)\s+
        "(?P<value>[^"]*)"\s*\)?""",
    re.IGNORECASE | re.VERBOSE,
)


def parse_membership_rule(rule: str) -> dict[str, Any]:
    """What a dynamic group's rule reads, when it reads one thing.

    Returns `{simple: bool, attribute, operator, value, clauses}`. `simple` is
    the only field a caller should act on: it means the rule is a single
    equality on one attribute, so setting that attribute to that value is
    exactly what puts an account in the group — and nothing else in the rule
    can contradict it.
    """
    text = str(rule or "").strip()
    clauses = [match.groupdict() for match in _RULE_CLAUSE.finditer(text)]
    joined = re.sub(r"\s+", " ", text).lower()
    has_or = " -or " in joined
    has_not = " -not " in joined
    simple = (
        len(clauses) == 1
        and clauses[0]["operator"].lower() == "eq"
        and not has_or
        and " -and " not in joined
        and not has_not
    )
    # An -and of equalities is the rule shape a licence group actually wants:
    # "is a student" *and* "is marked for this licence". Every clause has to
    # hold, so the plan is decidable — check the ones already true of the
    # account and write the one that is not. An -or is not: several different
    # writes would satisfy it and choosing between them is a guess.
    conjunction = (
        len(clauses) > 1
        and not has_or
        and not has_not
        and all(clause["operator"].lower() == "eq" for clause in clauses)
        # Every literal in the text has to be a clause this parser understood,
        # or something in the rule is doing work that is not being read.
        and joined.count(" -eq ") == len(clauses)
        and joined.count(" -and ") == len(clauses) - 1
    )
    # Safe to reason about clause by clause: every clause must hold, so a write
    # that breaks one breaks the rule. An -or is not - breaking one clause says
    # nothing, because another may still carry the membership.
    analyzable = bool(clauses) and not has_or and not has_not

    return {
        "rule": text,
        "simple": simple,
        "conjunction": conjunction,
        "analyzable": analyzable,
        "attribute": clauses[0]["attribute"] if clauses else "",
        "operator": clauses[0]["operator"] if clauses else "",
        "value": clauses[0]["value"] if clauses else "",
        "clauses": clauses,
    }


def describe_dynamic_groups(
    groups: list[dict[str, Any]],
    subscribed_skus: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Dynamic groups, with the licences they carry and the rule that fills them.

    Only groups that actually assign a licence are worth listing here: the rest
    are dynamic groups about something else, and they are the majority in any
    tenant.
    """
    names = {
        str(sku.get("skuId") or "").lower(): SKU_FRIENDLY_NAMES.get(
            str(sku.get("skuPartNumber") or "").upper(),
            str(sku.get("skuPartNumber") or ""),
        )
        for sku in subscribed_skus
    }
    described: list[dict[str, Any]] = []
    for group in groups:
        license_ids = [str(item.get("skuId") or "") for item in (group.get("assignedLicenses") or [])]
        licences = [names.get(sku_id.lower(), sku_id) for sku_id in license_ids]
        if not licences:
            continue
        dynamic = "DynamicMembership" in (group.get("groupTypes") or [])
        parsed = parse_membership_rule(str(group.get("membershipRule") or ""))
        if not dynamic:
            # A static group has no rule to read, and no attribute write can
            # move anybody in or out of it. Its members are explicit - which
            # also means they can be removed, unlike a dynamic group's.
            parsed.update(simple=False, conjunction=False, analyzable=False)
        described.append(
            {
                "group_id": str(group.get("id") or ""),
                "name": str(group.get("displayName") or ""),
                "licenses": licences,
                "license_ids": license_ids,
                "dynamic": dynamic,
                "processing_state": str(group.get("membershipRuleProcessingState") or ""),
                **parsed,
            }
        )
    described.sort(key=lambda item: item["name"].casefold())
    return described


#: On-prem attributes Warden will write to move an account between licence
#: groups, keyed by the Entra attribute a membership rule names.
#:
#: Short on purpose. A rule may read anything Entra holds, but Warden writes
#: on-prem and only these carry a value that is Warden's to set — `department`
#: and `jobTitle` are HR's, and `accountEnabled` is a lifecycle decision, not a
#: licensing one. A rule reading one of those is reported and refused rather
#: than satisfied by a write nobody asked for.
GROUP_RULE_WRITABLE_ATTRIBUTES: dict[str, str] = {
    # The one to key a licence rule on: nothing else in this app reads it.
    "extensionattribute4": "extension_attribute4",
    # Kept because an install may already use it this way. It carries a staff
    # marker in the student-domain pilot, so a rule reading it is workable but
    # not the one to reach for.
    "extensionattribute2": "extension_attribute2",
}

#: Attributes a licence rule may legitimately read and Warden must still refuse
#: to write, with the reason. These are not "not implemented" — they are fields
#: that mean something else, and a licence decision is not allowed to change
#: what they say.
GROUP_RULE_PROTECTED_ATTRIBUTES: dict[str, str] = {
    "extensionattribute1": (
        "extensionAttribute1 is the account's user type (Student or Staff). Import, reconcile, "
        "the audits, the non-person filter and user-type inference all read it, so changing it "
        "to move somebody between licences would tell the rest of the application they are no "
        "longer a student. Key the licence rule on a field that only means licensing."
    ),
    "extensionattribute3": (
        "extensionAttribute3 is the campus ID — this app's primary dedup key. Rewriting it would "
        "detach the account from its person."
    ),
    "extensionattribute9": (
        "extensionAttribute9 is the UCID, which comes from the source system rather than from a "
        "licensing decision."
    ),
}


#: Entra attribute → the key `get_user_detail` returns it under, for the clauses
#: a plan has to *check* rather than write. Wider than the writable set on
#: purpose: "is this already true" is a read, and reading department to confirm
#: a rule already holds is not the same as rewriting it.
_RULE_READABLE_ATTRIBUTES: dict[str, str] = {
    "extensionattribute1": "extension_attribute1",
    "extensionattribute2": "extension_attribute2",
    "extensionattribute3": "extension_attribute3",
    "extensionattribute4": "extension_attribute4",
    "extensionattribute9": "extension_attribute9",
    "department": "department",
    "jobtitle": "job_title",
    "usertype": "user_type",
    "country": "country",
}


def _classify_held(
    held: list[dict[str, Any]],
    target: dict[str, Any],
    clause: dict[str, str],
) -> tuple[list[str], list[dict[str, str]]]:
    """Which held groups the write releases, and which will still match.

    The exclusion clause is the whole point of the pattern: an A1 rule reading
    `extensionAttribute4 -ne "A3"` stops holding the moment that attribute is
    set to "A3", which is what frees the old licence. Reading only `-eq` clauses
    called that group a blocker and made the correct configuration look broken.
    """
    releases: list[str] = []
    blocking: list[dict[str, str]] = []
    for group in held:
        if group["group_id"] == target["group_id"]:
            continue
        if not group.get("analyzable"):
            blocking.append(
                {
                    "name": group["name"],
                    "rule": group["rule"],
                    "dynamic": bool(group.get("dynamic", True)),
                }
            )
            continue
        released = False
        for item in group["clauses"]:
            if item["attribute"].lower() != clause["attribute"].lower():
                continue
            operator = item["operator"].lower()
            same_value = item["value"].casefold() == clause["value"].casefold()
            # -eq on another value stops holding; -ne on this value stops holding.
            if (operator == "eq" and not same_value) or (operator == "ne" and same_value):
                released = True
                break
        (releases.append(group["name"]) if released else blocking.append(
            {"name": group["name"], "rule": group["rule"]}
        ))
    return releases, blocking


def _plan_conjunction(
    target: dict[str, Any],
    held: list[dict[str, Any]],
    current_values: dict[str, str],
    fail: Any,
) -> dict[str, Any]:
    """Satisfy `A -and B` by writing the one clause that is not already true.

    Every clause of an -and has to hold, so this is decidable rather than a
    guess: read the ones Warden can read, and if exactly one is outstanding and
    it is a licensing attribute, that clause is the write. Two outstanding
    clauses is refused — the second may be an identity fact, and a rule the
    account fails on two counts is not one account's problem to fix.
    """
    outstanding: list[dict[str, str]] = []
    unreadable: list[str] = []
    for clause in target["clauses"]:
        readable = _RULE_READABLE_ATTRIBUTES.get(clause["attribute"].lower())
        if not readable:
            unreadable.append(clause["attribute"])
            continue
        if str(current_values.get(readable, "")).strip().casefold() != clause["value"].casefold():
            outstanding.append(clause)

    if unreadable:
        return fail(
            f"'{target['name']}' keys on {', '.join(sorted(set(unreadable)))}, which Warden "
            "cannot read, so it cannot tell whether that part of the rule already holds.",
            target_group=target["name"],
        )
    if not outstanding:
        # Every clause already holds and the licence has not arrived: the rule
        # is satisfied and something downstream is behind.
        return {
            "actionable": True,
            "reason": "",
            "target_group": target["name"],
            "target_group_id": target["group_id"],
            "attribute": target["clauses"][0]["attribute"],
            "ldap_attribute": _RULE_READABLE_ATTRIBUTES[target["clauses"][0]["attribute"].lower()],
            "value": target["clauses"][0]["value"],
            "from_value": target["clauses"][0]["value"],
            "already_set": True,
            "releases": [],
            "blocking_groups": [],
            "held_groups": [],
        }
    if len(outstanding) > 1:
        described = ", ".join(f"{clause['attribute']} = '{clause['value']}'" for clause in outstanding)
        return fail(
            f"This account fails {len(outstanding)} clauses of '{target['name']}' ({described}). "
            "Warden writes one licensing attribute, not whatever else the rule asks for.",
            target_group=target["name"],
        )

    clause = outstanding[0]
    protected = GROUP_RULE_PROTECTED_ATTRIBUTES.get(clause["attribute"].lower())
    if protected:
        return fail(
            f"The only clause of '{target['name']}' this account fails is on "
            f"{clause['attribute']}, which Warden will not write for a licence change. "
            f"{protected}",
            target_group=target["name"],
        )
    ldap_attribute = GROUP_RULE_WRITABLE_ATTRIBUTES.get(clause["attribute"].lower())
    if not ldap_attribute:
        return fail(
            f"The only clause of '{target['name']}' this account fails is on "
            f"{clause['attribute']}, which Warden does not write.",
            target_group=target["name"],
        )

    releases, blocking = _classify_held(held, target, clause)

    return {
        "actionable": True,
        "reason": "",
        "target_group": target["name"],
        "target_group_id": target["group_id"],
        "attribute": clause["attribute"],
        "ldap_attribute": ldap_attribute,
        "value": clause["value"],
        "from_value": str(current_values.get(ldap_attribute, "")),
        "already_set": False,
        "releases": releases,
        "blocking_groups": blocking,
        "held_groups": [],
    }


def plan_group_move(
    *,
    target_sku_id: str,
    held_group_ids: list[str],
    groups: list[dict[str, Any]],
    current_values: dict[str, str] | None = None,
) -> dict[str, Any]:
    """What to write so the rules move an account onto the target licence.

    Returns `{actionable, attribute, ldap_attribute, value, from_value, …}` and,
    when it cannot be done, `reason` saying which of the four things was missing.
    Membership itself is never touched — it cannot be — so the whole plan is one
    attribute and one value.
    """
    held = [group for group in groups if group["group_id"] in set(held_group_ids)]

    def _describe_blockers() -> str:
        """The groups standing in the way, named with the rule that fills them.

        Without this, "no group carries that licence" is a true statement and a
        dead end: the operator is told the target has no rule to satisfy and
        nothing about the rule that is actually holding the old licence on.
        """
        if not held:
            return ""
        parts = []
        for group in held:
            if not group.get("dynamic", True):
                parts.append(
                    f"'{group['name']}' grants {', '.join(group['licenses'])} and is a static "
                    "group — no attribute changes its membership, but its members are explicit, "
                    "so the account can be removed from it directly."
                )
                continue
            writable = GROUP_RULE_WRITABLE_ATTRIBUTES.get(group["attribute"].lower())
            protected = GROUP_RULE_PROTECTED_ATTRIBUTES.get(group["attribute"].lower())
            if group["simple"] and protected:
                parts.append(
                    f"'{group['name']}' grants {', '.join(group['licenses'])} to anyone with "
                    f"{group['attribute']} = '{group['value']}'. {protected}"
                )
            elif group["simple"] and writable:
                parts.append(
                    f"'{group['name']}' grants {', '.join(group['licenses'])} to anyone with "
                    f"{group['attribute']} = '{group['value']}'; changing that attribute to "
                    "anything else drops the account out of it."
                )
            elif group["simple"]:
                parts.append(
                    f"'{group['name']}' grants {', '.join(group['licenses'])} via "
                    f"{group['attribute']} = '{group['value']}', which Warden does not write."
                )
            else:
                parts.append(
                    f"'{group['name']}' grants {', '.join(group['licenses'])} via a compound "
                    f"rule: {group['rule']}"
                )
        return " The licence already held comes from: " + " ".join(parts)

    def _fail(reason: str, **extra: Any) -> dict[str, Any]:
        return {
            "actionable": False,
            "reason": reason + _describe_blockers(),
            "held_groups": [
                {
                    "name": group["name"],
                    "rule": group["rule"],
                    "attribute": group["attribute"],
                    "value": group["value"],
                    "licenses": group["licenses"],
                    "writable": bool(GROUP_RULE_WRITABLE_ATTRIBUTES.get(group["attribute"].lower())),
                    "protected": bool(GROUP_RULE_PROTECTED_ATTRIBUTES.get(group["attribute"].lower())),
                    "simple": group["simple"],
                }
                for group in held
            ],
            **extra,
        }

    carriers = [
        group
        for group in groups
        if target_sku_id.lower() in {str(item).lower() for item in group.get("license_ids", [])}
    ]
    if not carriers:
        return _fail(
            "No dynamic group in this tenant carries that licence, so there is no membership "
            "rule to satisfy — assign it directly instead."
        )
    if len(carriers) > 1:
        names = ", ".join(group["name"] for group in carriers)
        return _fail(
            f"{len(carriers)} dynamic groups carry that licence ({names}). Warden will not "
            "choose between them."
        )

    target = carriers[0]
    if target.get("conjunction") and not target["simple"]:
        return _plan_conjunction(target, held, current_values or {}, _fail)
    if not target["simple"]:
        return _fail(
            f"'{target['name']}' has a membership rule Warden cannot read as one attribute and "
            f"one value ({target['rule']}). Satisfying it with a single write would be a guess.",
            target_group=target["name"],
        )

    protected = GROUP_RULE_PROTECTED_ATTRIBUTES.get(target["attribute"].lower())
    if protected:
        return _fail(
            f"'{target['name']}' keys on {target['attribute']}, which Warden will not write for "
            f"a licence change. {protected}",
            target_group=target["name"],
        )
    ldap_attribute = GROUP_RULE_WRITABLE_ATTRIBUTES.get(target["attribute"].lower())
    if not ldap_attribute:
        return _fail(
            f"'{target['name']}' keys on {target['attribute']}, which Warden does not write — "
            "it is not an attribute this app owns.",
            target_group=target["name"],
        )

    # The licence only frees up if the *old* group stops matching, and that is
    # only true when its rule reads the same attribute. Naming the ones that do
    # not is the difference between "this will work" and "this will add a licence
    # the tenant then refuses".
    current = (current_values or {}).get(ldap_attribute, "")
    releases, blocking_groups = _classify_held(
        held,
        target,
        {"attribute": target["attribute"], "operator": "eq", "value": target["value"]},
    )
    return {
        "actionable": True,
        "reason": "",
        "target_group": target["name"],
        "target_group_id": target["group_id"],
        "attribute": target["attribute"],
        "ldap_attribute": ldap_attribute,
        "value": target["value"],
        "from_value": current,
        "already_set": current == target["value"],
        "releases": releases,
        "blocking_groups": blocking_groups,
    }


def conflicting_direct_skus(
    message: str,
    *,
    subscribed_skus: list[dict[str, Any]],
    held: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """The licences Graph itself named as conflicting, minus the untouchable ones.

    Evidence-based rather than predictive: Microsoft does not publish the
    exclusivity table, so the only trustworthy statement about which licence is
    in the way is the refusal Graph just returned. This reads the service plan
    GUIDs out of it, maps them back to subscriptions, and keeps only the ones
    the account holds **directly** — a group-assigned licence cannot be removed
    on the user however clearly it is named.
    """
    match = _EXCLUSIVE_PLANS_PATTERN.search(str(message or ""))
    if not match:
        return []

    owners = service_plan_owners([plan.strip() for plan in match.group(1).split(",")], subscribed_skus)
    named = {name for names in owners.values() for name in names}
    direct = {
        str(state.get("skuId") or "").lower()
        for state in held
        if not str(state.get("assignedByGroup") or "").strip()
    }

    removable: list[dict[str, str]] = []
    for sku in subscribed_skus:
        part = str(sku.get("skuPartNumber") or "")
        name = SKU_FRIENDLY_NAMES.get(part.upper(), part)
        sku_id = str(sku.get("skuId") or "")
        if name in named and sku_id.lower() in direct:
            removable.append({"sku_id": sku_id, "name": name})
    return removable
