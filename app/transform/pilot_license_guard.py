"""Will a student keep their M365 license when the pilot migration renames them?

A pilot migration rewrites the account's UPN, mail, sAMAccountName and proxy
addresses. AD Connect carries all of that to Entra. What happens to the license
depends on where it comes from:

* **Assigned directly** to the user — it is on the user object and survives a
  rename untouched.
* **Inherited from a static group** — membership is a list of objects, not a
  rule, so a rename changes nothing.
* **Inherited from a dynamic group** — kept only while the group's rule still
  matches. A rule that reads one of the attributes the migration rewrites
  (`user.userPrincipalName -endsWith "@mvsu.edu"` is the classic) stops matching
  the moment the new UPN syncs, and the license is removed with no error
  anywhere: the account just stops being licensed.

The install could not say which of these applies to its students, so the
migration reads it per account and refuses the third case before writing.
Pure logic; the Graph reads are the service's.
"""

from __future__ import annotations

import re
from typing import Any

#: Entra attributes a pilot migration changes once AD Connect syncs it.
MIGRATION_CHANGED_ATTRIBUTES = frozenset(
    {
        "userprincipalname",
        "mail",
        "proxyaddresses",
        "onpremisessamaccountname",
        "onpremisesuserprincipalname",
    }
)

_RULE_ATTRIBUTE = re.compile(r"\buser\.([A-Za-z0-9_]+)", re.IGNORECASE)


def rule_attributes(rule: str) -> set[str]:
    """Every `user.<attribute>` a membership rule reads, lower-cased."""
    return {match.lower() for match in _RULE_ATTRIBUTE.findall(rule or "")}


def is_dynamic(group: dict[str, Any]) -> bool:
    return "DynamicMembership" in (group.get("groupTypes") or []) or bool(group.get("membershipRule"))


def assess_licenses(
    assignment_states: list[dict[str, Any]],
    groups_by_id: dict[str, dict[str, Any]],
    sku_names: dict[str, str],
) -> dict[str, Any]:
    """Where each of one user's licenses comes from, and which a migration would drop.

    `assignment_states` is the user's `licenseAssignmentStates`; `groups_by_id`
    maps group id to the group (with `membershipRule`); `sku_names` maps a SKU id
    to a readable part number. Returns `licenses` — one entry per license, for
    the before-snapshot — and `at_risk`, the ones held through a dynamic group
    whose rule reads something the migration changes.

    A license from a group this tenant listing does not contain is reported as
    unreadable and treated as at risk: "could not check" must not read as safe.
    """
    licenses: list[dict[str, Any]] = []
    at_risk: list[dict[str, Any]] = []
    for state in assignment_states or []:
        sku_id = str(state.get("skuId") or "").lower()
        if not sku_id:
            continue
        if str(state.get("state") or "Active").lower() not in {"active", "activewithwarning"}:
            # An errored or disabled assignment is not a license the student has.
            continue
        sku = sku_names.get(sku_id, sku_id)
        group_id = str(state.get("assignedByGroup") or "")
        if not group_id:
            licenses.append({"sku_id": sku_id, "sku": sku, "source": "direct"})
            continue
        group = groups_by_id.get(group_id.lower())
        if group is None:
            entry = {"sku_id": sku_id, "sku": sku, "source": f"group {group_id}", "group_id": group_id}
            licenses.append(entry)
            at_risk.append(
                {
                    **entry,
                    "reason": f"{sku} comes from group {group_id}, which could not be read to check its rule",
                }
            )
            continue
        name = str(group.get("displayName") or group_id)
        entry = {"sku_id": sku_id, "sku": sku, "source": f"group {name}", "group_id": group_id}
        licenses.append(entry)
        if not is_dynamic(group):
            continue
        rule = str(group.get("membershipRule") or "")
        touched = sorted(rule_attributes(rule) & MIGRATION_CHANGED_ATTRIBUTES)
        if touched:
            at_risk.append(
                {
                    **entry,
                    "attributes": touched,
                    "rule": rule,
                    "reason": (
                        f"{sku} comes from dynamic group '{name}', whose rule reads "
                        f"{', '.join('user.' + a for a in touched)} — the migration changes that, "
                        "so the group would drop this student and the license with it"
                    ),
                }
            )
    return {"licenses": licenses, "at_risk": at_risk}


def compare_licenses(before: list[dict[str, Any]], now_sku_ids: set[str]) -> list[dict[str, Any]]:
    """The before-snapshot licenses the account no longer holds."""
    return [item for item in before or [] if str(item.get("sku_id") or "").lower() not in now_sku_ids]


def pilot_domain_problem(domain: dict[str, Any] | None, name: str) -> str:
    """Why the pilot domain cannot carry sign-ins yet, or "" when it can.

    A UPN on a domain the tenant has not verified is replaced by AD Connect with
    `@<tenant>.onmicrosoft.com` — every student migrated would sign in with an
    address nobody told them.
    """
    if not domain:
        return (
            f"{name} is not a domain in this Microsoft 365 tenant. Add and verify it in the "
            "Microsoft 365 admin center before migrating: until then AD Connect would give every "
            "migrated student an @…onmicrosoft.com sign-in instead."
        )
    if not domain.get("isVerified"):
        return (
            f"{name} is added to the tenant but not verified. Finish verification first: AD "
            "Connect replaces a UPN on an unverified domain with @…onmicrosoft.com."
        )
    services = {str(item).lower() for item in domain.get("supportedServices") or []}
    if services and "email" not in services:
        return (
            f"{name} is verified but not set up for Email in the tenant, so mail to the new "
            "addresses would not be delivered. Enable the Email service for the domain first."
        )
    return ""
