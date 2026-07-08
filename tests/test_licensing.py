from __future__ import annotations

from unittest.mock import MagicMock

from app.azure.licensing import assign_license_for_user, license_label_for_user_type, resolve_sku_id


def test_license_label_defaults() -> None:
    cfg = {"student": {"sku_name": "Office A1 Students"}, "staff": {"sku_name": "Office A1 Faculty"}}
    assert license_label_for_user_type("student", cfg) == "Office A1 Students"
    assert license_label_for_user_type("staff", cfg) == "Office A1 Faculty"


def test_resolve_sku_id_by_part_number() -> None:
    skus = [
        {"skuId": "student-guid", "skuPartNumber": "M365EDU_A1_STUDENT"},
        {"skuId": "faculty-guid", "skuPartNumber": "STANDARDWOFFPACK_FACULTY"},
    ]
    student_id = resolve_sku_id(skus, user_type="student", type_cfg={"sku_name": "Office A1 Students"})
    staff_id = resolve_sku_id(skus, user_type="staff", type_cfg={"sku_name": "Office A1 Faculty"})
    assert student_id == "student-guid"
    assert staff_id == "faculty-guid"


def test_resolve_sku_id_uses_configured_guid() -> None:
    skus = [{"skuId": "configured-guid", "skuPartNumber": "M365EDU_A1_STUDENT"}]
    resolved = resolve_sku_id(
        skus,
        user_type="student",
        type_cfg={"sku_id": "configured-guid", "sku_name": "Office A1 Students"},
    )
    assert resolved == "configured-guid"


def test_assign_license_sets_location_and_assigns() -> None:
    graph = MagicMock()
    graph.wait_for_user_by_upn.return_value = {
        "id": "user-1",
        "userPrincipalName": "jane.doe@mvsu.edu",
        "usageLocation": "",
    }
    graph.get_license_details.return_value = []
    graph.assign_license.return_value = {"value": []}

    result = assign_license_for_user(
        graph,
        upn="jane.doe@mvsu.edu",
        user_type="student",
        license_cfg={
            "usage_location": "US",
            "usage_location_label": "United States",
            "student": {"sku_name": "Office A1 Students"},
            "staff": {"sku_name": "Office A1 Faculty"},
        },
        subscribed_skus=[{"skuId": "student-guid", "skuPartNumber": "M365EDU_A1_STUDENT"}],
        wait_for_user=lambda upn, timeout, poll: graph.wait_for_user_by_upn(upn, timeout, poll),
    )

    assert result["status"] == "ASSIGNED"
    graph.set_usage_location.assert_called_once_with("user-1", "US")
    graph.assign_license.assert_called_once_with("user-1", add_sku_ids=["student-guid"])


def test_assign_license_skips_when_already_assigned() -> None:
    graph = MagicMock()
    graph.wait_for_user_by_upn.return_value = {
        "id": "user-1",
        "userPrincipalName": "jane.doe@mvsu.edu",
        "usageLocation": "US",
    }
    graph.get_license_details.return_value = [{"skuId": "student-guid"}]

    result = assign_license_for_user(
        graph,
        upn="jane.doe@mvsu.edu",
        user_type="student",
        license_cfg={
            "usage_location": "US",
            "usage_location_label": "United States",
            "student": {"sku_name": "Office A1 Students"},
            "staff": {"sku_name": "Office A1 Faculty"},
        },
        subscribed_skus=[{"skuId": "student-guid", "skuPartNumber": "M365EDU_A1_STUDENT"}],
        wait_for_user=lambda upn, timeout, poll: graph.wait_for_user_by_upn(upn, timeout, poll),
    )

    assert result["status"] == "ALREADY_ASSIGNED"
    graph.assign_license.assert_not_called()
