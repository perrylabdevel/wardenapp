from __future__ import annotations

import re
import time
from typing import Any, Callable

from app.transform.license_roster import SKU_FRIENDLY_NAMES

# Common Entra SKU part numbers for education A1 plans.
_DEFAULT_STUDENT_SKU_PARTS = (
    "M365EDU_A1_STUDENT",
    "STANDARDWOFFPACK_STUDENT",
    "OFFICE365EDU_STUDENT",
)
_DEFAULT_STAFF_SKU_PARTS = (
    "M365EDU_A1_FACULTY",
    "STANDARDWOFFPACK_FACULTY",
    "OFFICE365EDU_FACULTY",
)


def _normalize_match_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def license_label_for_user_type(user_type: str, license_cfg: dict[str, Any]) -> str:
    type_cfg = license_cfg.get(user_type, {}) or {}
    return str(type_cfg.get("sku_name") or "").strip() or (
        "Office A1 Students" if user_type == "student" else "Office A1 Faculty"
    )


def _describe(sku: dict[str, Any]) -> dict[str, Any]:
    part = str(sku.get("skuPartNumber") or "").strip()
    prepaid = sku.get("prepaidUnits") or {}
    enabled = int(prepaid.get("enabled") or 0)
    consumed = int(sku.get("consumedUnits") or 0)
    return {
        "sku_id": str(sku.get("skuId") or ""),
        "part_number": part,
        "name": SKU_FRIENDLY_NAMES.get(part.upper(), part),
        "available_units": enabled - consumed,
    }


def resolve_sku(
    subscribed_skus: list[dict[str, Any]],
    *,
    user_type: str,
    type_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Which tenant subscription an import should assign, and how it was chosen.

    Returns the chosen SKU with `matched_by`, or `sku_id: ""` with a `reason`
    naming what the tenant actually subscribes to. The reason is the point: a
    licence that cannot be resolved used to fail every row with a message no
    screen displayed, so an install whose staff SKU had been renamed looked
    exactly like one where licensing had simply not run.
    """
    described = [_describe(sku) for sku in subscribed_skus]
    catalogue = ", ".join(
        f"{item['name']} ({item['part_number']})" for item in described if item["part_number"]
    ) or "none"

    configured_id = str(type_cfg.get("sku_id") or "").strip()
    if configured_id:
        for item in described:
            if item["sku_id"].lower() == configured_id.lower():
                return {**item, "matched_by": "sku_id"}
        # Configured by hand and not in the tenant's list: honour it rather than
        # overriding an operator, but say so - Graph will refuse an id the
        # tenant does not hold, and this is where that becomes readable.
        return {
            "sku_id": configured_id,
            "part_number": "",
            "name": license_label_for_user_type(user_type, {user_type: type_cfg}),
            "available_units": 0,
            "matched_by": "sku_id_unlisted",
            "reason": (
                f"licensing.{user_type}.sku_id is not one of this tenant's subscriptions "
                f"({catalogue})"
            ),
        }

    part_numbers = type_cfg.get("sku_part_numbers")
    if isinstance(part_numbers, list) and part_numbers:
        wanted = {str(part).strip().upper() for part in part_numbers if str(part).strip()}
    else:
        wanted = set(
            _DEFAULT_STUDENT_SKU_PARTS if user_type == "student" else _DEFAULT_STAFF_SKU_PARTS
        )
    for item in described:
        if item["part_number"] and item["part_number"].upper() in wanted:
            return {**item, "matched_by": "part_number"}

    sku_name = str(type_cfg.get("sku_name") or "").strip()
    normalized_name = _normalize_match_text(sku_name)
    if not normalized_name:
        return {
            "sku_id": "",
            "part_number": "",
            "name": license_label_for_user_type(user_type, {user_type: type_cfg}),
            "available_units": 0,
            "matched_by": "",
            "reason": (
                f"licensing.{user_type} names no SKU, and none of "
                f"{', '.join(sorted(wanted))} is in this tenant's subscriptions ({catalogue})"
            ),
        }

    # The configured name is whatever an operator typed. It may be the part
    # number, the name a licensing page shows, or - as the shipped default is -
    # neither ("Office A1 Faculty" is not what Microsoft calls anything).
    for item in described:
        if normalized_name in (
            _normalize_match_text(item["part_number"]),
            _normalize_match_text(item["name"]),
        ):
            return {**item, "matched_by": "sku_name"}
    for item in described:
        if normalized_name and normalized_name in _normalize_match_text(item["name"]):
            return {**item, "matched_by": "sku_name_partial"}

    # Last resort: "the faculty one" / "the student one". This used to take the
    # first match in Graph's ordering, which on a tenant holding A1, A3 and A5
    # for the same population is a coin toss - and a coin toss that lands on an
    # exhausted subscription fails every row.
    audience = "student" if "student" in normalized_name else "faculty" if "faculty" in normalized_name else ""
    if audience:
        candidates = [
            item for item in described if audience.upper() in item["part_number"].upper()
        ]
        with_seats = [item for item in candidates if item["available_units"] > 0]
        pool = with_seats or candidates
        if len(pool) == 1:
            chosen = {**pool[0], "matched_by": "audience"}
            if len(candidates) > 1:
                # Say that the seat count decided it. Routing around an
                # exhausted subscription is the right answer and a silent one is
                # not: the operator asked for "the faculty licence" and got a
                # specific product, and the one they meant may be the empty one.
                skipped = [item for item in candidates if item["sku_id"] != chosen["sku_id"]]
                chosen["reason"] = (
                    f"'{sku_name}' matched {len(candidates)} subscriptions and seats decided it: "
                    f"chose {chosen['name']} ({chosen['available_units']} left) over "
                    + ", ".join(f"{item['name']} ({item['available_units']} left)" for item in skipped)
                    + f". Set licensing.{user_type}.sku_id to choose deliberately."
                )
            return chosen
        if len(pool) > 1:
            return {
                "sku_id": "",
                "part_number": "",
                "name": sku_name,
                "available_units": 0,
                "matched_by": "",
                "reason": (
                    f"'{sku_name}' matches {len(pool)} of this tenant's subscriptions "
                    f"({', '.join(item['name'] for item in pool)}) and Warden will not guess "
                    f"between them. Set licensing.{user_type}.sku_id to the one to assign."
                ),
            }

    return {
        "sku_id": "",
        "part_number": "",
        "name": sku_name,
        "available_units": 0,
        "matched_by": "",
        "reason": (
            f"'{sku_name}' does not match any of this tenant's subscriptions ({catalogue}). "
            f"Set licensing.{user_type}.sku_name to one of those names, or "
            f"licensing.{user_type}.sku_id to its id."
        ),
    }


def resolve_sku_id(
    subscribed_skus: list[dict[str, Any]],
    *,
    user_type: str,
    type_cfg: dict[str, Any],
) -> str | None:
    """Resolve a tenant SKU id for student or staff license assignment."""
    resolved = resolve_sku(subscribed_skus, user_type=user_type, type_cfg=type_cfg)
    return resolved["sku_id"] or None


def _await_usage_location(
    graph: Any,
    user_id: str,
    wanted: str,
    *,
    settle_seconds: float,
    attempts: int,
) -> bool:
    """Wait until Entra reports the usage location that was just written.

    Returns False if it never does — the caller still tries the assignment,
    because the licensing service may accept a value this read has not caught
    up to, but a failure can then say which of the two it was.
    """
    for index in range(max(attempts, 1)):
        # Reads before it sleeps. A directory that is already consistent is the
        # common case, and paying the settle interval up front would add it to
        # every account of a several-hundred-row import.
        if index:
            time.sleep(max(settle_seconds, 0.1))
        try:
            refreshed = graph.get_user_by_id(user_id) or {}
        except Exception:
            continue
        if str(refreshed.get("usageLocation") or "").strip().upper() == wanted:
            return True
    return False


def assign_license_for_user(
    graph: Any,
    *,
    upn: str,
    user_type: str,
    license_cfg: dict[str, Any],
    subscribed_skus: list[dict[str, Any]],
    wait_for_user: Callable[[str, float, float], dict[str, Any] | None],
    initial_wait_seconds: float = 0,
) -> dict[str, Any]:
    """Assign the configured M365 license to a synced cloud user."""
    usage_location = str(license_cfg.get("usage_location") or "US").strip().upper()
    usage_label = str(license_cfg.get("usage_location_label") or "United States").strip()
    license_label = license_label_for_user_type(user_type, license_cfg)
    type_cfg = license_cfg.get(user_type, {}) or {}
    resolved = resolve_sku(subscribed_skus, user_type=user_type, type_cfg=type_cfg)
    sku_id = resolved["sku_id"]
    if not sku_id:
        return {
            "status": "FAILED",
            "message": (
                f"Could not resolve the {license_label} subscription for {user_type} accounts: "
                f"{resolved.get('reason', 'no matching tenant subscription')}"
            ),
        }
    # What was actually chosen travels with every outcome, success or not. The
    # job report is the only place an operator can check that "Office A1
    # Faculty" resolved to the subscription they meant.
    chosen = {
        "sku_id": sku_id,
        "sku_part_number": resolved["part_number"],
        "sku_name": resolved["name"],
        "sku_matched_by": resolved["matched_by"],
    }
    notes: list[str] = []
    if resolved["matched_by"] in {"audience", "sku_name_partial", "sku_id_unlisted"}:
        notes.append(
            resolved.get("reason")
            or (
                f"'{license_label}' was matched loosely to {resolved['name']} "
                f"({resolved['part_number']}) - set licensing.{user_type}.sku_id to pin it"
            )
        )
    if resolved["part_number"] and resolved["available_units"] <= 0:
        # Warned before the attempt rather than reported after it. A tenant can
        # go negative when a subscription is reduced below what is already
        # assigned, and then every row fails on a Graph refusal that says
        # nothing about seats.
        notes.append(
            f"{resolved['name']} ({resolved['part_number']}) has "
            f"{resolved['available_units']} seats left, so Entra will refuse new "
            "assignments until seats are reclaimed or the subscription is raised."
        )
    if notes:
        chosen["sku_note"] = " ".join(notes)

    if initial_wait_seconds > 0:
        time.sleep(initial_wait_seconds)

    timeout = float(license_cfg.get("cloud_user_timeout_seconds", 180))
    poll = float(license_cfg.get("cloud_user_poll_seconds", 15))
    cloud_user = wait_for_user(upn, timeout, poll)
    if not cloud_user:
        return {
            **chosen,
            "status": "FAILED",
            "message": (
                f"Cloud user not found for {upn} after {int(timeout)}s — "
                "run Azure AD Connect sync and retry license assignment"
            ),
        }

    user_id = str(cloud_user.get("id") or "")
    if not user_id:
        return {**chosen, "status": "FAILED", "message": f"Cloud user for {upn} has no object id"}

    current_location = str(cloud_user.get("usageLocation") or "").strip().upper()
    location_just_set = False
    location_confirmed = True
    if current_location != usage_location:
        try:
            graph.set_usage_location(user_id, usage_location)
        except Exception as exc:
            # Reported here rather than thrown, because the caller's blanket
            # handler would attribute a usage-location refusal to the licence.
            # Setting a location needs User.ReadWrite.All, which is a separate
            # grant from the one that assigns the licence - so an install with
            # only LicenseAssignment.ReadWrite.All fails every account here.
            return {
                **chosen,
                "status": "FAILED",
                "message": (
                    f"Could not set usage location {usage_location} on {upn}: {exc}. "
                    "Assigning a license needs the User.ReadWrite.All grant as well as "
                    "LicenseAssignment.ReadWrite.All."
                ),
            }
        location_just_set = True
        # Entra refuses the assignment until the write is visible to the
        # licensing service, and that is not the moment the PATCH returns. The
        # old code fired the first assignment immediately after it and then
        # retried twice three seconds apart, so a directory that took longer
        # than six seconds to propagate produced "License assignment cannot be
        # done for user with invalid usage location" - a message about a value
        # Warden had just written. Confirm the read-back instead of racing it.
        location_confirmed = _await_usage_location(
            graph,
            user_id,
            usage_location,
            settle_seconds=float(license_cfg.get("usage_location_settle_seconds", 3)),
            attempts=int(license_cfg.get("usage_location_confirm_attempts", 5)),
        )

    assigned = {str(item.get("skuId")) for item in graph.get_license_details(user_id)}
    if sku_id in assigned:
        return {
            **chosen,
            "status": "ALREADY_ASSIGNED",
            "message": f"{license_label} already assigned ({usage_label})",
        }

    retry_delay = float(license_cfg.get("usage_location_settle_seconds", 3))
    max_attempts = int(license_cfg.get("assign_attempts", 3)) if location_just_set else 1
    last_error = ""
    for attempt in range(max(max_attempts, 1)):
        if attempt > 0:
            # Backs off rather than repeating the same interval: what is being
            # waited on is directory propagation, and three identical three-second
            # tries measure one six-second window, not three chances.
            time.sleep(retry_delay * (attempt + 1))
        try:
            graph.assign_license(user_id, add_sku_ids=[sku_id])
            return {
                **chosen,
                "usage_location_confirmed": location_confirmed,
                "status": "ASSIGNED",
                "message": (
                    f"Assigned {resolved['name']} with usage location {usage_label}"
                ),
            }
        except Exception as exc:
            last_error = str(exc)
            if attempt + 1 >= max(max_attempts, 1):
                break

    detail = ""
    if "usage location" in last_error.lower():
        # Name the value Entra actually holds. "Invalid usage location" about an
        # attribute Warden set moments earlier is unactionable on its own, and
        # the two causes need opposite fixes: a location that never landed is a
        # propagation or permission problem, while one that landed and was then
        # replaced is AD Connect exporting the on-prem `c` over the top.
        try:
            latest = graph.get_user_by_id(user_id) or {}
        except Exception:
            latest = {}
        held = str(latest.get("usageLocation") or "").strip() or "(none)"
        synced = latest.get("onPremisesSyncEnabled")
        detail = f" Entra currently reports usageLocation={held}"
        if not location_confirmed:
            detail += f", and the write of {usage_location} was never read back"
        if synced:
            detail += (
                "; the account is synced from on-prem, so check that `c` is US on the "
                "AD object - AD Connect will export it over any cloud value"
            )
        detail += "."

    return {
        **chosen,
        "usage_location_confirmed": location_confirmed,
        "status": "FAILED",
        "message": (
            f"{resolved['name']} ({resolved['part_number']}) was refused for {upn}: "
            f"{last_error}{detail}"
            if last_error
            else f"License assignment failed for {upn}"
        ),
    }
