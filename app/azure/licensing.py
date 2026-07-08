from __future__ import annotations

import re
import time
from typing import Any, Callable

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


def resolve_sku_id(
    subscribed_skus: list[dict[str, Any]],
    *,
    user_type: str,
    type_cfg: dict[str, Any],
) -> str | None:
    """Resolve a tenant SKU id for student or staff license assignment."""
    configured_id = str(type_cfg.get("sku_id") or "").strip()
    if configured_id:
        for sku in subscribed_skus:
            if str(sku.get("skuId", "")).lower() == configured_id.lower():
                return str(sku["skuId"])
        return configured_id

    part_numbers = type_cfg.get("sku_part_numbers")
    if isinstance(part_numbers, list) and part_numbers:
        wanted = {str(part).strip().upper() for part in part_numbers if str(part).strip()}
    else:
        wanted = set(
            _DEFAULT_STUDENT_SKU_PARTS if user_type == "student" else _DEFAULT_STAFF_SKU_PARTS
        )

    for sku in subscribed_skus:
        part = str(sku.get("skuPartNumber") or "").strip().upper()
        if part and part in wanted:
            return str(sku["skuId"])

    sku_name = str(type_cfg.get("sku_name") or "").strip()
    if sku_name:
        normalized_name = _normalize_match_text(sku_name)
        for sku in subscribed_skus:
            part = str(sku.get("skuPartNumber") or "")
            normalized_part = _normalize_match_text(part)
            if normalized_name and normalized_name in normalized_part:
                return str(sku["skuId"])
            if "student" in normalized_name and "STUDENT" in part.upper():
                return str(sku["skuId"])
            if "faculty" in normalized_name and "FACULTY" in part.upper():
                return str(sku["skuId"])

    return None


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
    sku_id = resolve_sku_id(subscribed_skus, user_type=user_type, type_cfg=type_cfg)
    if not sku_id:
        return {
            "status": "FAILED",
            "message": f"Could not resolve SKU for {license_label} in tenant subscriptions",
        }

    if initial_wait_seconds > 0:
        time.sleep(initial_wait_seconds)

    timeout = float(license_cfg.get("cloud_user_timeout_seconds", 180))
    poll = float(license_cfg.get("cloud_user_poll_seconds", 15))
    cloud_user = wait_for_user(upn, timeout, poll)
    if not cloud_user:
        return {
            "status": "FAILED",
            "message": (
                f"Cloud user not found for {upn} after {int(timeout)}s — "
                "run Azure AD Connect sync and retry license assignment"
            ),
        }

    user_id = str(cloud_user.get("id") or "")
    if not user_id:
        return {"status": "FAILED", "message": f"Cloud user for {upn} has no object id"}

    current_location = str(cloud_user.get("usageLocation") or "").strip().upper()
    location_just_set = False
    if current_location != usage_location:
        graph.set_usage_location(user_id, usage_location)
        location_just_set = True

    assigned = {str(item.get("skuId")) for item in graph.get_license_details(user_id)}
    if sku_id in assigned:
        return {
            "status": "ALREADY_ASSIGNED",
            "message": f"{license_label} already assigned ({usage_label})",
            "sku_id": sku_id,
        }

    retry_delay = float(license_cfg.get("usage_location_settle_seconds", 3))
    max_attempts = 3 if location_just_set else 1
    last_error = ""
    for attempt in range(max_attempts):
        if attempt > 0:
            time.sleep(retry_delay)
        try:
            graph.assign_license(user_id, add_sku_ids=[sku_id])
            return {
                "status": "ASSIGNED",
                "message": f"Assigned {license_label} with usage location {usage_label}",
                "sku_id": sku_id,
            }
        except Exception as exc:
            last_error = str(exc)
            if attempt + 1 >= max_attempts:
                break

    return {"status": "FAILED", "message": last_error or "License assignment failed"}
