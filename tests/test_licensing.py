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
            "usage_location_settle_seconds": 0.01,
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


def _sku(sku_id: str, part: str, *, enabled: int = 100, consumed: int = 0) -> dict:
    return {
        "skuId": sku_id,
        "skuPartNumber": part,
        "prepaidUnits": {"enabled": enabled},
        "consumedUnits": consumed,
    }


def test_resolve_sku_matches_the_name_a_licensing_page_shows() -> None:
    """The tenant's own product name resolves, not just the part number."""
    from app.azure.licensing import resolve_sku

    skus = [_sku("faculty-guid", "ENTERPRISEPACKPLUS_FACULTY")]
    resolved = resolve_sku(
        skus, user_type="staff", type_cfg={"sku_name": "Office 365 A3 for faculty"}
    )
    assert resolved["sku_id"] == "faculty-guid"
    assert resolved["matched_by"] == "sku_name"


def test_resolve_sku_prefers_a_subscription_with_seats() -> None:
    """"The faculty one" is not an answer when the first one is exhausted."""
    from app.azure.licensing import resolve_sku

    skus = [
        _sku("a5-guid", "ENTERPRISEPREMIUM_FACULTY", enabled=10, consumed=10),
        _sku("a1-guid", "STANDARDWOFFPACK_IW_FACULTY", enabled=500, consumed=12),
    ]
    resolved = resolve_sku(skus, user_type="staff", type_cfg={"sku_name": "Office A1 Faculty"})
    assert resolved["sku_id"] == "a1-guid"
    assert resolved["matched_by"] == "audience"


def test_resolve_sku_refuses_to_guess_between_two_faculty_subscriptions() -> None:
    """Two live candidates is a decision, and it is not Warden's to make."""
    from app.azure.licensing import resolve_sku

    skus = [
        _sku("a3-guid", "ENTERPRISEPACKPLUS_FACULTY"),
        _sku("a5-guid", "ENTERPRISEPREMIUM_FACULTY"),
    ]
    resolved = resolve_sku(skus, user_type="staff", type_cfg={"sku_name": "Office A1 Faculty"})
    assert resolved["sku_id"] == ""
    assert "licensing.staff.sku_id" in resolved["reason"]


def test_resolve_sku_names_the_tenant_catalogue_when_nothing_matches() -> None:
    """The reason has to say what the tenant does have, or it is not a reason."""
    from app.azure.licensing import resolve_sku

    skus = [_sku("student-guid", "STANDARDWOFFPACK_STUDENT")]
    resolved = resolve_sku(skus, user_type="staff", type_cfg={"sku_name": "Office A1 Faculty"})
    assert resolved["sku_id"] == ""
    assert "Office 365 A1 for students" in resolved["reason"]


def test_assign_license_failure_names_the_unresolved_sku() -> None:
    graph = MagicMock()
    result = assign_license_for_user(
        graph,
        upn="jane.staff@mvsu.edu",
        user_type="staff",
        license_cfg={"staff": {"sku_name": "Office A1 Faculty"}},
        subscribed_skus=[_sku("student-guid", "STANDARDWOFFPACK_STUDENT")],
        wait_for_user=lambda upn, timeout, poll: None,
    )
    assert result["status"] == "FAILED"
    assert "Office A1 Faculty" in result["message"]
    assert "Office 365 A1 for students" in result["message"]
    graph.assign_license.assert_not_called()


def test_assign_license_records_which_sku_it_chose() -> None:
    graph = MagicMock()
    graph.get_license_details.return_value = []
    result = assign_license_for_user(
        graph,
        upn="jane.staff@mvsu.edu",
        user_type="staff",
        license_cfg={"usage_location": "US", "staff": {"sku_name": "Office A1 Faculty"}},
        subscribed_skus=[_sku("faculty-guid", "STANDARDWOFFPACK_FACULTY")],
        wait_for_user=lambda upn, timeout, poll: {"id": "user-1", "usageLocation": "US"},
    )
    assert result["status"] == "ASSIGNED"
    assert result["sku_part_number"] == "STANDARDWOFFPACK_FACULTY"
    assert result["sku_name"] == "Office 365 A1 for faculty"


def test_assign_license_waits_for_the_usage_location_it_just_wrote() -> None:
    """The write is not visible to the licensing service the moment it returns.

    Firing the assignment straight after the PATCH is what produced
    "License assignment cannot be done for user with invalid usage location"
    about a value Warden had set seconds earlier.
    """
    graph = MagicMock()
    graph.get_license_details.return_value = []
    # Entra catches up on the second read.
    graph.get_user_by_id.side_effect = [
        {"id": "user-1", "usageLocation": None},
        {"id": "user-1", "usageLocation": "US"},
    ]

    result = assign_license_for_user(
        graph,
        upn="zack.staff@mvsu.edu",
        user_type="staff",
        license_cfg={
            "usage_location": "US",
            "usage_location_settle_seconds": 0.01,
            "staff": {"sku_name": "Office A1 Faculty"},
        },
        subscribed_skus=[_sku("faculty-guid", "STANDARDWOFFPACK_FACULTY")],
        wait_for_user=lambda upn, timeout, poll: {"id": "user-1", "usageLocation": ""},
    )

    assert result["status"] == "ASSIGNED"
    assert result["usage_location_confirmed"] is not False
    assert graph.get_user_by_id.call_count == 2
    # The assignment is attempted only after the read-back agrees.
    assert graph.assign_license.call_count == 1


def test_a_usage_location_refusal_says_what_entra_holds() -> None:
    """"Invalid usage location" about a value we just wrote is unactionable alone."""
    graph = MagicMock()
    graph.get_license_details.return_value = []
    graph.get_user_by_id.return_value = {
        "id": "user-1",
        "usageLocation": None,
        "onPremisesSyncEnabled": True,
    }
    graph.assign_license.side_effect = Exception(
        "Request_BadRequest: License assignment cannot be done for user with "
        "invalid usage location."
    )

    result = assign_license_for_user(
        graph,
        upn="zack.staff@mvsu.edu",
        user_type="staff",
        license_cfg={
            "usage_location": "US",
            "usage_location_settle_seconds": 0.01,
            "usage_location_confirm_attempts": 2,
            "assign_attempts": 2,
            "staff": {"sku_name": "Office A1 Faculty"},
        },
        subscribed_skus=[_sku("faculty-guid", "STANDARDWOFFPACK_FACULTY")],
        wait_for_user=lambda upn, timeout, poll: {"id": "user-1", "usageLocation": ""},
    )

    assert result["status"] == "FAILED"
    assert result["usage_location_confirmed"] is False
    assert "usageLocation=(none)" in result["message"]
    assert "never read back" in result["message"]
    # And it names the thing that would silently undo a cloud write.
    assert "AD Connect will export it over any cloud value" in result["message"]


def test_a_usage_location_write_that_is_refused_names_the_missing_grant() -> None:
    """Setting the location needs a different grant from assigning the licence."""
    graph = MagicMock()
    graph.set_usage_location.side_effect = Exception("Authorization_RequestDenied")

    result = assign_license_for_user(
        graph,
        upn="zack.staff@mvsu.edu",
        user_type="staff",
        license_cfg={"usage_location": "US", "staff": {"sku_name": "Office A1 Faculty"}},
        subscribed_skus=[_sku("faculty-guid", "STANDARDWOFFPACK_FACULTY")],
        wait_for_user=lambda upn, timeout, poll: {"id": "user-1", "usageLocation": ""},
    )

    assert result["status"] == "FAILED"
    assert "User.ReadWrite.All" in result["message"]
    graph.assign_license.assert_not_called()


def test_seats_deciding_between_two_subscriptions_is_said_out_loud() -> None:
    """Routing around an exhausted subscription is right, and silence is not.

    The operator asked for "the faculty licence" and gets a specific product.
    The one they meant may be the empty one.
    """
    from app.azure.licensing import resolve_sku

    # Neither part number is in the built-in staff list, so resolution falls
    # through to "the faculty one" — which is where seats get a say.
    skus = [
        _sku("a3-guid", "ENTERPRISEPACKPLUS_FACULTY", enabled=130, consumed=132),
        _sku("a1plus-guid", "STANDARDWOFFPACK_IW_FACULTY", enabled=1155, consumed=811),
    ]
    resolved = resolve_sku(skus, user_type="staff", type_cfg={"sku_name": "Office A1 Faculty"})
    assert resolved["sku_id"] == "a1plus-guid"
    assert resolved["matched_by"] == "audience"
    assert "seats decided it" in resolved["reason"]
    assert "Office 365 A3 for faculty (-2 left)" in resolved["reason"]


def test_a_subscription_with_no_seats_warns_before_the_attempt() -> None:
    """A tenant goes negative when a subscription drops below what is assigned."""
    graph = MagicMock()
    graph.get_license_details.return_value = []
    result = assign_license_for_user(
        graph,
        upn="zack.staff@mvsu.edu",
        user_type="staff",
        license_cfg={
            "usage_location": "US",
            "usage_location_settle_seconds": 0.01,
            "staff": {"sku_name": "Office 365 A3 for faculty"},
        },
        subscribed_skus=[_sku("a3-guid", "ENTERPRISEPACKPLUS_FACULTY", enabled=130, consumed=132)],
        wait_for_user=lambda upn, timeout, poll: {"id": "user-1", "usageLocation": "US"},
    )
    assert result["status"] == "ASSIGNED"
    assert "-2 seats left" in result["sku_note"]
    assert "refuse new assignments" in result["sku_note"]
