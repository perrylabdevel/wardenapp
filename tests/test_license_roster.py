from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.services.license_service import LicenseService
from app.transform.license_roster import (
    describe_skus,
    find_sku,
    parse_license_roster,
    summarize_license_rows,
)

# The roster as it actually arrives: a spreadsheet export, tab-separated, with
# name columns nobody licensing anything needs and a Type column that is a
# department's word rather than Warden's.
ROSTER_TSV = """ID\tFull Name\tFirst Name\tMiddle Name\tLast Name\tType
202145017\tZander Boyden\tZander\t\tBoyden\tMCIS Major
202146400\tTemitope  Oladipupo\tTemitope\t\tOladipupo\tMCIS Major
202244961\tTyler  Patterson\tTyler\t\tPatterson\tMCIS Major
"""

SUBSCRIBED = [
    {
        "skuId": "aaaa-1111",
        "skuPartNumber": "ENTERPRISEPACKPLUS_STUUSEBNFT",
        "consumedUnits": 40,
        "prepaidUnits": {"enabled": 100, "warning": 0, "suspended": 0},
    },
    {
        "skuId": "bbbb-2222",
        "skuPartNumber": "STANDARDWOFFPACK_STUDENT",
        "consumedUnits": 6000,
        "prepaidUnits": {"enabled": 6000, "warning": 0, "suspended": 0},
    },
]


# --------------------------------------------------------------- parsing


def test_a_tab_separated_export_is_read_without_being_converted_first() -> None:
    parsed = parse_license_roster(ROSTER_TSV)
    ids = [row["extension_attribute3"] for row in parsed["rows"]]
    assert ids == ["202145017", "202146400", "202244961"]
    assert parsed["delimiter"] == "tab"
    assert parsed["id_column"] == "id"
    # The name comes along for the ride: it is what the operator recognises when
    # an ID turns out to belong to somebody else.
    assert parsed["rows"][0]["display_name"] == "Zander Boyden"
    assert parsed["rows"][0]["roster_type"] == "MCIS Major"


def test_the_same_export_saved_as_csv_reads_identically() -> None:
    csv_text = ROSTER_TSV.replace("\t", ",")
    assert [row["extension_attribute3"] for row in parse_license_roster(csv_text)["rows"]] == [
        "202145017",
        "202146400",
        "202244961",
    ]


def test_a_bare_column_of_ids_needs_no_header() -> None:
    parsed = parse_license_roster("202145017\n202146400\n")
    assert parsed["unique_ids"] == 2
    assert all(row["status"] == "PENDING" for row in parsed["rows"])


def test_v_prefixed_campus_ids_are_accepted() -> None:
    """Both ID forms are live here and neither is going away.

    config.yaml's student-identity allowlist carries V00191090 and 202354414
    side by side. A digits-only rule rejected every V-form ID in a roster, with
    a message that read as though the roster were wrong.
    """
    parsed = parse_license_roster(
        "ID,Full Name\nV00189207,Somebody Else\nV00196533,Matthew Ashby\n202145017,Zander Boyden\n"
    )
    assert [row["status"] for row in parsed["rows"]] == ["PENDING"] * 3
    assert [row["extension_attribute3"] for row in parsed["rows"]] == [
        "V00189207",
        "V00196533",
        "202145017",
    ]


def test_a_v_prefix_is_case_folded_so_one_person_is_one_row() -> None:
    parsed = parse_license_roster("ID\nV00196533\nv00196533\n")
    # AD matches extensionAttribute3 case-insensitively, so these are the same
    # person; without folding they would be two rows and two lookups.
    assert parsed["rows"][0]["extension_attribute3"] == "V00196533"
    assert parsed["rows"][1]["status"] == "DUPLICATE"
    assert parsed["unique_ids"] == 1


def test_a_headerless_column_of_v_ids_is_still_a_roster() -> None:
    parsed = parse_license_roster("V00189207\nV00196533\n")
    assert parsed["unique_ids"] == 2
    assert all(row["status"] == "PENDING" for row in parsed["rows"])


def test_the_invalid_id_message_names_both_accepted_forms() -> None:
    parsed = parse_license_roster("ID\n202145017\nX00196533\n")
    detail = parsed["rows"][1]["details"]
    assert parsed["rows"][1]["status"] == "INVALID_ID"
    # The message has to say what is accepted, not only that this was not.
    assert "V00189207" in detail and "202145017" in detail


def test_a_spreadsheet_without_an_id_column_is_refused_by_name() -> None:
    with pytest.raises(ValueError, match="No ID column found"):
        parse_license_roster("Full Name,Type\nZander Boyden,MCIS Major\n")


def test_ucid_is_not_mistaken_for_the_campus_id() -> None:
    # UCID is extensionAttribute9 - a different number for the same person.
    # Licensing the wrong column would resolve nobody and look like a bad roster.
    parsed = parse_license_roster("UCID,ID\n900001,202145017\n")
    assert parsed["id_column"] == "id"
    assert parsed["rows"][0]["extension_attribute3"] == "202145017"


def test_unusable_lines_are_reported_rather_than_dropped() -> None:
    parsed = parse_license_roster(
        "ID,Full Name\n202145017,Zander Boyden\n,Missing Id\nnot-an-id,Bad Id\n202145017,Repeat\n"
    )
    statuses = [row["status"] for row in parsed["rows"]]
    # A line silently dropped is a person who never gets a license and never
    # appears in a report.
    assert statuses == ["PENDING", "NO_ID", "INVALID_ID", "DUPLICATE"]
    assert {issue["code"] for issue in parsed["issues"]} == {
        "ROSTER_DUPLICATE_IDS",
        "ROSTER_UNUSABLE_LINES",
    }


def test_the_roster_cap_is_enforced_before_any_lookup() -> None:
    many = "ID\n" + "\n".join(str(202100000 + index) for index in range(30))
    with pytest.raises(ValueError, match="cap is 10"):
        parse_license_roster(many, max_rows=10)


# ------------------------------------------------------------------ SKUs


def test_skus_are_described_with_the_name_a_licensing_page_uses() -> None:
    described = describe_skus(SUBSCRIBED)
    a3 = next(sku for sku in described if sku["part_number"] == "ENTERPRISEPACKPLUS_STUUSEBNFT")
    # "ENTERPRISEPACKPLUS_STUUSEBNFT" is not what the request for it says.
    assert a3["name"] == "Office 365 A3 for students use benefit"
    assert a3["available_units"] == 60


def test_a_sku_can_be_chosen_by_id_part_number_or_name() -> None:
    described = describe_skus(SUBSCRIBED)
    for wanted in (
        "aaaa-1111",
        "ENTERPRISEPACKPLUS_STUUSEBNFT",
        "Office 365 A3 for students use benefit",
    ):
        assert find_sku(described, wanted)["sku_id"] == "aaaa-1111"
    assert find_sku(described, "Office 365 A9") is None


def test_an_exhausted_subscription_reports_no_seats_rather_than_hiding_it() -> None:
    described = describe_skus(SUBSCRIBED)
    a1 = next(sku for sku in described if sku["part_number"] == "STANDARDWOFFPACK_STUDENT")
    assert a1["available_units"] == 0


# --------------------------------------------------------------- service


def _service() -> LicenseService:
    service = LicenseService()
    service.license_cfg = {"enabled": True, "usage_location": "US", "roster_max": 2000, "assign_max": 500}
    return service


def _graph(*, cloud_user=None, licenses=None, states=None):
    graph = MagicMock()
    graph.list_subscribed_skus.return_value = SUBSCRIBED
    graph.get_user_by_identity.return_value = cloud_user
    graph.get_license_details.return_value = licenses or []
    # licenseAssignmentStates is what the preview reads: it carries the sku and
    # where it came from, which licenseDetails does not.
    graph.get_license_assignment_states.return_value = states or [
        {"skuId": str(item.get("skuId"))} for item in (licenses or [])
    ]
    return graph


def _ad_match(**overrides):
    base = dict(
        dn="CN=Zander Boyden,OU=process,DC=mvsu,DC=edu",
        sam_account_name="zander.boyden",
        user_principal_name="zander.boyden@mvsu.edu",
        mail="zander.boyden@mvsu.edu",
        extension_attribute3="202145017",
        display_name="Zander Boyden",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _preview(service, graph, matches):
    client = MagicMock()
    client.__enter__ = lambda self: client
    client.__exit__ = lambda self, *args: None
    client.find_users_by_student_id.side_effect = lambda campus_id: matches.get(campus_id, [])
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch.object(
        LicenseService, "_ad_client", return_value=client
    ):
        return service.preview("ID\n202145017\n", sku="aaaa-1111")


def test_preview_marks_a_resolved_unlicensed_account_ready() -> None:
    job = _preview(
        _service(),
        _graph(cloud_user={"id": "cloud-1", "usageLocation": "US"}),
        {"202145017": [_ad_match()]},
    )
    row = job.rows[0]
    assert row["status"] == "READY"
    assert row["distinguished_name"].startswith("CN=Zander")
    assert row["license_name"] == "Office 365 A3 for students use benefit"


def test_preview_never_guesses_between_two_accounts_sharing_an_id() -> None:
    job = _preview(
        _service(),
        _graph(cloud_user={"id": "cloud-1"}),
        {"202145017": [_ad_match(), _ad_match(sam_account_name="z.boyden2")]},
    )
    # Picking one would license whichever happened to rank first.
    assert job.rows[0]["status"] == "AMBIGUOUS"
    assert "Resolve the duplicate" in job.rows[0]["details"]


def test_preview_separates_not_in_ad_from_not_yet_in_entra() -> None:
    missing = _preview(_service(), _graph(cloud_user=None), {})
    assert missing.rows[0]["status"] == "NOT_FOUND"

    unsynced = _preview(_service(), _graph(cloud_user=None), {"202145017": [_ad_match()]})
    # Different problem, different fix: this one is waiting on a sync cycle.
    assert unsynced.rows[0]["status"] == "NO_CLOUD_USER"
    assert "AD Connect sync" in unsynced.rows[0]["details"]


def test_preview_reports_an_account_that_already_holds_the_license() -> None:
    job = _preview(
        _service(),
        _graph(cloud_user={"id": "cloud-1", "usageLocation": "US"}, licenses=[{"skuId": "aaaa-1111"}]),
        {"202145017": [_ad_match()]},
    )
    assert job.rows[0]["status"] == "ALREADY_ASSIGNED"


def test_preview_warns_when_the_roster_is_larger_than_the_subscription() -> None:
    service = _service()
    graph = _graph(cloud_user={"id": "cloud-1", "usageLocation": "US"})
    graph.list_subscribed_skus.return_value = [
        {**SUBSCRIBED[0], "consumedUnits": 100, "prepaidUnits": {"enabled": 100}}
    ]
    job = _preview(service, graph, {"202145017": [_ad_match()]})
    codes = {issue["code"] for issue in job.issues}
    # Seats are a decision made before the run, not a failure discovered during it.
    assert "LICENSE_SEATS_SHORT" in codes


def test_assign_refuses_rows_the_preview_did_not_resolve() -> None:
    service = _service()
    with patch.object(LicenseService, "_graph_client", return_value=_graph()):
        with pytest.raises(ValueError, match="only rows the preview marked"):
            service.assign(
                [{"status": "NOT_FOUND", "extension_attribute3": "202145017"}],
                sku="aaaa-1111",
                dry_run=True,
            )


def test_a_dry_run_assigns_nothing_and_still_reports_every_row() -> None:
    service = _service()
    graph = _graph()
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch(
        "app.services.license_service.assign_license_for_user"
    ) as writer:
        job = service.assign(
            [
                {"status": "READY", "user_principal_name": "zander.boyden@mvsu.edu"},
                {"status": "NOT_FOUND", "display_name": "Nobody"},
            ],
            sku="aaaa-1111",
            dry_run=True,
        )
    writer.assert_not_called()
    statuses = [row["status"] for row in job.rows]
    assert statuses == ["DRY_ASSIGN", "SKIPPED"]
    assert job.summary["LICENSE_NAME"] == "Office 365 A3 for students use benefit"


def test_a_live_assign_delegates_to_the_shared_licensing_write() -> None:
    service = _service()
    graph = _graph()
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch(
        "app.services.license_service.assign_license_for_user",
        return_value={"status": "ASSIGNED", "message": "Assigned Office 365 A3"},
    ) as writer:
        job = service.assign(
            [{"status": "READY", "user_principal_name": "zander.boyden@mvsu.edu"}],
            sku="aaaa-1111",
            dry_run=False,
        )
    # The import path's writer, not a second copy: it sets usage location,
    # refuses to double-assign and retries the settle race.
    assert writer.call_count == 1
    chosen = writer.call_args.kwargs["license_cfg"]["_roster"]
    assert chosen["sku_id"] == "aaaa-1111"
    assert job.rows[0]["status"] == "ASSIGNED"


def test_summary_counts_every_verdict_plus_the_seats_left() -> None:
    rows = [{"status": "READY"}, {"status": "READY"}, {"status": "NOT_FOUND"}]
    summary = summarize_license_rows(rows, sku=describe_skus(SUBSCRIBED)[0])
    assert summary["READY"] == 2
    assert summary["NOT_FOUND"] == 1
    assert summary["ROSTER_ROWS"] == 3
    assert "SEATS_AVAILABLE" in summary


# --- mutually exclusive service plans --------------------------------------

CONFLICT_ERROR = (
    "Request_BadRequest: License assignment failed because service plans "
    "0a4983bb-d3e5-4a09-95d8-b2d0127b3df5,63038b2c-28d0-45f6-bc36-33062963b498 "
    "are mutually exclusive"
)

SUBSCRIBED_WITH_PLANS = [
    {
        **SUBSCRIBED[0],
        "servicePlans": [{"servicePlanId": "63038b2c-28d0-45f6-bc36-33062963b498"}],
    },
    {
        **SUBSCRIBED[1],
        "servicePlans": [{"servicePlanId": "0a4983bb-d3e5-4a09-95d8-b2d0127b3df5"}],
    },
]


def test_the_conflict_error_names_the_license_rather_than_two_guids() -> None:
    from app.transform.license_roster import explain_license_conflict

    text = explain_license_conflict(
        CONFLICT_ERROR,
        subscribed_skus=SUBSCRIBED_WITH_PLANS,
        held=[{"skuId": "bbbb-2222"}],
        target_name="Office 365 A3 for students use benefit",
    )
    # "service plans <guid>,<guid> are mutually exclusive" is true and unusable.
    assert "Office 365 A1 for students" in text
    assert "assigned directly" in text
    # The original stays: it is what a support case needs.
    assert "0a4983bb" in text


def test_a_group_assigned_conflict_says_the_user_object_cannot_clear_it() -> None:
    from app.transform.license_roster import explain_license_conflict

    text = explain_license_conflict(
        CONFLICT_ERROR,
        subscribed_skus=SUBSCRIBED_WITH_PLANS,
        held=[{"skuId": "bbbb-2222", "assignedByGroup": "group-guid-1"}],
        target_name="Office 365 A3 for students use benefit",
    )
    # No user-level call removes an inherited license; saying "clear it" would
    # send an operator at something that cannot work.
    assert "group group-guid-1" in text
    assert "has to leave that group" in text


def test_an_unrelated_failure_is_passed_through_untouched() -> None:
    from app.transform.license_roster import explain_license_conflict

    assert explain_license_conflict(
        "Authorization_RequestDenied", subscribed_skus=SUBSCRIBED_WITH_PLANS
    ) == "Authorization_RequestDenied"


def test_the_preview_records_what_the_account_already_holds_and_from_where() -> None:
    job = _preview(
        _service(),
        _graph(
            cloud_user={"id": "cloud-1", "usageLocation": "US"},
            states=[{"skuId": "bbbb-2222", "assignedByGroup": "group-guid-1"}],
        ),
        {"202145017": [_ad_match()]},
    )
    row = job.rows[0]
    # A group-held licence is no longer READY - see the GROUP_LICENSED test
    # below - but what it holds and where from is recorded either way.
    assert row["status"] == "GROUP_LICENSED"
    assert "Office 365 A1 for students (group group-guid-1)" in row["current_licenses"]
    assert row["group_assigned_licenses"]


# --- dynamic group membership rules ----------------------------------------
#
# Membership of a dynamic group cannot be changed through any API — Graph
# refuses an add or remove, because the rule owns it. So the only lever is the
# attribute the rule reads, and reading the rule is what makes that a fact
# rather than a guess.

DYNAMIC_GROUPS = [
    {
        "id": "group-a3",
        "displayName": "Lic-A3-Students",
        "groupTypes": ["DynamicMembership"],
        "membershipRule": '(user.extensionAttribute2 -eq "A3Student")',
        "membershipRuleProcessingState": "On",
        "assignedLicenses": [{"skuId": "aaaa-1111"}],
    },
    {
        "id": "group-a1",
        "displayName": "Lic-A1-Students",
        "groupTypes": ["DynamicMembership"],
        "membershipRule": '(user.department -eq "Students") -and (user.accountEnabled -eq true)',
        "membershipRuleProcessingState": "On",
        "assignedLicenses": [{"skuId": "bbbb-2222"}],
    },
    {
        "id": "group-other",
        "displayName": "All staff (no licence)",
        "groupTypes": ["DynamicMembership"],
        "membershipRule": '(user.extensionAttribute1 -eq "Staff")',
        "assignedLicenses": [],
    },
]


def test_a_single_equality_rule_is_readable_as_one_attribute_and_value() -> None:
    from app.transform.license_roster import parse_membership_rule

    parsed = parse_membership_rule('(user.extensionAttribute2 -eq "A3Student")')
    assert parsed["simple"] is True
    assert parsed["attribute"] == "extensionAttribute2"
    assert parsed["value"] == "A3Student"


def test_a_compound_rule_is_reported_but_never_treated_as_actionable() -> None:
    from app.transform.license_roster import parse_membership_rule

    parsed = parse_membership_rule('(user.department -eq "Students") -and (user.accountEnabled -eq true)')
    # Writing one attribute cannot satisfy a compound rule with any confidence,
    # and a wrong write moves somebody into the wrong licence.
    assert parsed["simple"] is False
    assert parsed["rule"]


def test_only_licence_carrying_dynamic_groups_are_described() -> None:
    from app.transform.license_roster import describe_dynamic_groups

    described = describe_dynamic_groups(DYNAMIC_GROUPS, SUBSCRIBED)
    names = [group["name"] for group in described]
    # Most dynamic groups in a tenant are about something else entirely.
    assert names == ["Lic-A1-Students", "Lic-A3-Students"]
    a3 = next(group for group in described if group["group_id"] == "group-a3")
    assert a3["licenses"] == ["Office 365 A3 for students use benefit"]
    assert a3["simple"] is True


def test_the_service_separates_actionable_rules_from_unreadable_ones() -> None:
    service = _service()
    graph = MagicMock()
    graph.iter_dynamic_groups.return_value = DYNAMIC_GROUPS
    graph.list_subscribed_skus.return_value = SUBSCRIBED
    with patch.object(LicenseService, "_graph_client", return_value=graph):
        result = service.list_dynamic_groups()
    assert [group["name"] for group in result["actionable"]] == ["Lic-A3-Students"]
    assert [group["name"] for group in result["unreadable"]] == ["Lic-A1-Students"]


def test_an_account_licensed_by_a_group_is_not_offered_a_direct_assignment() -> None:
    job = _preview(
        _service(),
        _graph(
            cloud_user={"id": "cloud-1", "usageLocation": "US"},
            states=[{"skuId": "bbbb-2222", "assignedByGroup": "group-a1"}],
        ),
        {"202145017": [_ad_match()]},
    )
    row = job.rows[0]
    # Graph refuses the add when the plans are exclusive, and no user-level call
    # can remove the blocker - so READY here would promise something that cannot
    # happen, once per row.
    assert row["status"] == "GROUP_LICENSED"
    assert "cannot be removed on the user" in row["details"]
    from app.services.license_service import ASSIGNABLE_STATUSES

    assert "GROUP_LICENSED" not in ASSIGNABLE_STATUSES


# --- moving between dynamic licence groups ---------------------------------


def _groups():
    from app.transform.license_roster import describe_dynamic_groups

    return describe_dynamic_groups(
        [
            {
                "id": "group-a3",
                "displayName": "Lic-A3-Students",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute2 -eq "A3Student")',
                "assignedLicenses": [{"skuId": "aaaa-1111"}],
            },
            {
                "id": "group-a1",
                "displayName": "Lic-A1-Students",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute2 -eq "A1Student")',
                "assignedLicenses": [{"skuId": "bbbb-2222"}],
            },
        ],
        SUBSCRIBED,
    )


def test_a_plan_names_the_attribute_write_and_what_it_releases() -> None:
    from app.transform.license_roster import plan_group_move

    plan = plan_group_move(
        target_sku_id="aaaa-1111",
        held_group_ids=["group-a1"],
        groups=_groups(),
        current_values={"extension_attribute2": "A1Student"},
    )
    assert plan["actionable"] is True
    assert (plan["ldap_attribute"], plan["value"]) == ("extension_attribute2", "A3Student")
    assert plan["from_value"] == "A1Student"
    # The old licence only frees up if the old rule stops matching.
    assert plan["releases"] == ["Lic-A1-Students"]
    assert plan["blocking_groups"] == []


def test_a_rule_reading_an_attribute_warden_does_not_own_is_refused() -> None:
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    groups = describe_dynamic_groups(
        [
            {
                "id": "group-a3",
                "displayName": "Lic-A3",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.department -eq "Students")',
                "assignedLicenses": [{"skuId": "aaaa-1111"}],
            }
        ],
        SUBSCRIBED,
    )
    plan = plan_group_move(target_sku_id="aaaa-1111", held_group_ids=[], groups=groups)
    # department is HR's field, not Warden's.
    assert plan["actionable"] is False
    assert "does not write" in plan["reason"]


def test_an_old_group_on_a_different_attribute_is_named_as_still_matching() -> None:
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    groups = describe_dynamic_groups(
        [
            {
                "id": "group-a3",
                "displayName": "Lic-A3",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute2 -eq "A3Student")',
                "assignedLicenses": [{"skuId": "aaaa-1111"}],
            },
            {
                "id": "group-a1",
                "displayName": "Lic-A1",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.department -eq "Students") -and (user.accountEnabled -eq true)',
                "assignedLicenses": [{"skuId": "bbbb-2222"}],
            },
        ],
        SUBSCRIBED,
    )
    plan = plan_group_move(target_sku_id="aaaa-1111", held_group_ids=["group-a1"], groups=groups)
    # The write works and still does not solve the problem: A1 keeps matching,
    # so the exclusive-plan refusal comes straight back.
    assert plan["actionable"] is True
    assert plan["releases"] == []
    assert plan["blocking_groups"][0]["name"] == "Lic-A1"


def test_a_group_move_reports_queued_rather_than_assigned() -> None:
    service = _service()
    editor = MagicMock()
    editor.edit_user.return_value = SimpleNamespace(job_id="edit-1", rows=[{"status": "UPDATED"}])
    row = {
        "status": "NEEDS_GROUP_MOVE",
        "distinguished_name": "CN=Zander Boyden,OU=DirsyncTesting OU,DC=mvsu,DC=edu",
        "group_move": {
            "actionable": True,
            "attribute": "extensionAttribute2",
            "ldap_attribute": "extension_attribute2",
            "value": "A3Student",
            "from_value": "A1Student",
            "target_group": "Lic-A3-Students",
            "releases": ["Lic-A1-Students"],
            "blocking_groups": [],
        },
    }
    with patch("app.services.user_editor_service.UserEditorService", return_value=editor):
        job = service.move_groups([row], dry_run=False)

    editor.edit_user.assert_called_once()
    assert editor.edit_user.call_args[0][1] == {"extension_attribute2": "A3Student"}
    # Three systems act after Warden does, so claiming ASSIGNED would be a lie.
    assert job.rows[0]["status"] == "QUEUED"
    assert "preview again" in job.rows[0]["details"]


def test_a_group_move_dry_run_writes_nothing() -> None:
    service = _service()
    editor = MagicMock()
    editor.edit_user.return_value = SimpleNamespace(job_id="edit-1", rows=[{"status": "DRY_UPDATE"}])
    row = {
        "status": "NEEDS_GROUP_MOVE",
        "distinguished_name": "CN=X,DC=mvsu,DC=edu",
        "group_move": {
            "actionable": True,
            "attribute": "extensionAttribute2",
            "ldap_attribute": "extension_attribute2",
            "value": "A3Student",
            "from_value": "",
            "target_group": "Lic-A3",
            "releases": [],
            "blocking_groups": [],
        },
    }
    with patch("app.services.user_editor_service.UserEditorService", return_value=editor):
        job = service.move_groups([row], dry_run=True)
    assert editor.edit_user.call_args.kwargs["dry_run"] is True
    assert job.rows[0]["status"] == "DRY_GROUP_MOVE"


def test_one_run_never_writes_two_different_values() -> None:
    service = _service()
    rows = [
        {
            "status": "NEEDS_GROUP_MOVE",
            "distinguished_name": f"CN=User{index},DC=mvsu,DC=edu",
            "group_move": {
                "actionable": True,
                "attribute": "extensionAttribute2",
                "ldap_attribute": "extension_attribute2",
                "value": value,
                "from_value": "",
                "target_group": value,
                "releases": [],
                "blocking_groups": [],
            },
        }
        for index, value in enumerate(("A3Student", "A5Student"))
    ]
    # Two writes under one confirmation would be two different licence outcomes.
    with pytest.raises(ValueError, match="more than one write"):
        service.move_groups(rows, dry_run=True)


def test_when_no_group_carries_the_target_the_blocker_is_still_named() -> None:
    """The dead-end case, which is the one this install is actually in.

    A1 is delivered by a group and A3 is not carried by any group. "No group
    carries that licence" is true and useless on its own: the rule holding the
    old licence on is the thing the operator has to act on, and it is knowable.
    """
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    groups = describe_dynamic_groups(
        [
            {
                "id": "group-a1",
                "displayName": "Lic-A1-Students",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute2 -eq "A1Student")',
                "assignedLicenses": [{"skuId": "bbbb-2222"}],
            }
        ],
        SUBSCRIBED,
    )
    plan = plan_group_move(
        target_sku_id="aaaa-1111", held_group_ids=["group-a1"], groups=groups
    )
    assert plan["actionable"] is False
    assert "Lic-A1-Students" in plan["reason"]
    assert "extensionAttribute2 = 'A1Student'" in plan["reason"]
    # And structurally, so the UI can offer the release rather than prose alone.
    blocker = plan["held_groups"][0]
    assert blocker["writable"] is True
    assert blocker["attribute"] == "extensionAttribute2"


def test_warden_refuses_to_write_the_user_type_attribute_for_a_licence() -> None:
    """MVSU's A1 group keys on extensionAttribute1 -eq "Student".

    That field is the account's user type, and import, reconcile, the audits,
    the non-person filter and user-type inference all read it. Dropping somebody
    out of the A1 group by changing it would tell the rest of the application
    they are no longer a student — a licence decision rewriting an identity fact.
    """
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    groups = describe_dynamic_groups(
        [
            {
                "id": "group-a3",
                "displayName": "Lic-A3",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute1 -eq "A3Student")',
                "assignedLicenses": [{"skuId": "aaaa-1111"}],
            }
        ],
        SUBSCRIBED,
    )
    plan = plan_group_move(target_sku_id="aaaa-1111", held_group_ids=[], groups=groups)
    assert plan["actionable"] is False
    assert "user type" in plan["reason"]


def test_the_campus_id_and_ucid_are_protected_too() -> None:
    from app.transform.license_roster import GROUP_RULE_PROTECTED_ATTRIBUTES

    # Neither is a licensing field: one is the dedup key, the other comes from
    # the source system.
    assert "extensionattribute3" in GROUP_RULE_PROTECTED_ATTRIBUTES
    assert "extensionattribute9" in GROUP_RULE_PROTECTED_ATTRIBUTES


# --- the configuration this install is moving to ---------------------------
#
# A licensing marker that means nothing else, and an A1 rule that excludes it.
# One write moves a student across and releases the old licence, and it says
# nothing about who they are.

PROPOSED_GROUPS = [
    {
        "id": "g-a1",
        "displayName": "Office 365 A1 for students",
        "groupTypes": ["DynamicMembership"],
        "membershipRule": '(user.extensionAttribute1 -eq "Student") -and (user.extensionAttribute4 -ne "A3")',
        "assignedLicenses": [{"skuId": "bbbb-2222"}],
    },
    {
        "id": "g-a3",
        "displayName": "Office 365 A3 for students",
        "groupTypes": ["DynamicMembership"],
        "membershipRule": '(user.extensionAttribute1 -eq "Student") -and (user.extensionAttribute4 -eq "A3")',
        "assignedLicenses": [{"skuId": "aaaa-1111"}],
    },
]


def _proposed():
    from app.transform.license_roster import describe_dynamic_groups

    return describe_dynamic_groups(PROPOSED_GROUPS, SUBSCRIBED)


def test_an_and_of_equalities_is_satisfied_by_the_one_outstanding_clause() -> None:
    from app.transform.license_roster import plan_group_move

    plan = plan_group_move(
        target_sku_id="aaaa-1111",
        held_group_ids=["g-a1"],
        groups=_proposed(),
        current_values={"extension_attribute1": "Student", "extension_attribute4": ""},
    )
    # "is a student" already holds and is not rewritten; only the licensing
    # marker is outstanding, so that clause is the whole write.
    assert plan["actionable"] is True
    assert (plan["attribute"], plan["value"]) == ("extensionAttribute4", "A3")
    assert plan["ldap_attribute"] == "extension_attribute4"


def test_an_exclusion_clause_counts_as_a_release_not_a_blocker() -> None:
    from app.transform.license_roster import plan_group_move

    plan = plan_group_move(
        target_sku_id="aaaa-1111",
        held_group_ids=["g-a1"],
        groups=_proposed(),
        current_values={"extension_attribute1": "Student", "extension_attribute4": ""},
    )
    # extensionAttribute4 -ne "A3" stops holding the moment it is set to "A3" -
    # that is the whole point of the pattern. Reading only -eq clauses called
    # the correct configuration broken.
    assert plan["releases"] == ["Office 365 A1 for students"]
    assert plan["blocking_groups"] == []


def test_an_account_failing_two_clauses_is_refused_rather_than_half_fixed() -> None:
    from app.transform.license_roster import plan_group_move

    plan = plan_group_move(
        target_sku_id="aaaa-1111",
        held_group_ids=[],
        groups=_proposed(),
        current_values={"extension_attribute1": "Staff", "extension_attribute4": ""},
    )
    # The other clause is an identity fact. Writing the licensing marker alone
    # would leave the account outside the group and the operator none the wiser.
    assert plan["actionable"] is False
    assert "fails 2 clauses" in plan["reason"]


def test_a_rule_with_or_is_never_reasoned_about_clause_by_clause() -> None:
    from app.transform.license_roster import parse_membership_rule

    parsed = parse_membership_rule(
        '(user.extensionAttribute4 -eq "A3") -or (user.department -eq "Honors")'
    )
    # Breaking one clause of an -or says nothing: the other may still carry it.
    assert parsed["analyzable"] is False
    assert parsed["conjunction"] is False
    assert parsed["simple"] is False


def test_extension_attribute_4_is_the_writable_licensing_field() -> None:
    from app.transform.license_roster import (
        GROUP_RULE_PROTECTED_ATTRIBUTES,
        GROUP_RULE_WRITABLE_ATTRIBUTES,
    )
    from app.services.user_editor_service import FIELD_TO_LDAP

    assert GROUP_RULE_WRITABLE_ATTRIBUTES["extensionattribute4"] == "extension_attribute4"
    assert "extensionattribute4" not in GROUP_RULE_PROTECTED_ATTRIBUTES
    # And the user editor can actually write it, or the plan would be a plan
    # for a write that fails at validation.
    assert FIELD_TO_LDAP["extension_attribute4"] == "extensionAttribute4"


def test_a_bare_licensing_rule_serves_students_and_staff_alike() -> None:
    """The A3 rule dropped its "is a student" clause, because staff need it too.

    That is simpler for Warden, not harder: a single equality is the shape it
    plans best, and the A1 exclusion still does the releasing.
    """
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    groups = describe_dynamic_groups(
        [
            {
                "id": "g-a1s",
                "displayName": "Office 365 A1 for students",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute1 -eq "Student") -and (user.extensionAttribute4 -ne "A3")',
                "assignedLicenses": [{"skuId": "bbbb-2222"}],
            },
            {
                "id": "g-a3",
                "displayName": "Office 365 A3",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute4 -eq "A3")',
                "assignedLicenses": [{"skuId": "aaaa-1111"}],
            },
        ],
        SUBSCRIBED,
    )
    plan = plan_group_move(
        target_sku_id="aaaa-1111",
        held_group_ids=["g-a1s"],
        groups=groups,
        current_values={"extension_attribute1": "Student", "extension_attribute4": ""},
    )
    assert (plan["attribute"], plan["value"]) == ("extensionAttribute4", "A3")
    # The asymmetry is fine: the exclusion lives on the group being left.
    assert plan["releases"] == ["Office 365 A1 for students"]
    assert plan["blocking_groups"] == []


def test_a_licence_group_without_the_exclusion_is_named_as_still_matching() -> None:
    """The catch that comes with serving staff from the same A3 group.

    A faculty A1 group keyed only on user type has nothing to stop it matching
    once the licensing marker is set, so a staff member would hold both and
    Entra would refuse the pair — the original error, one population over.
    """
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    groups = describe_dynamic_groups(
        [
            {
                "id": "g-a1f",
                "displayName": "Office 365 A1 for faculty",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute1 -eq "Staff")',
                "assignedLicenses": [{"skuId": "bbbb-2222"}],
            },
            {
                "id": "g-a3",
                "displayName": "Office 365 A3",
                "groupTypes": ["DynamicMembership"],
                "membershipRule": '(user.extensionAttribute4 -eq "A3")',
                "assignedLicenses": [{"skuId": "aaaa-1111"}],
            },
        ],
        SUBSCRIBED,
    )
    plan = plan_group_move(
        target_sku_id="aaaa-1111",
        held_group_ids=["g-a1f"],
        groups=groups,
        current_values={"extension_attribute1": "Staff", "extension_attribute4": ""},
    )
    assert plan["actionable"] is True
    assert plan["releases"] == []
    assert plan["blocking_groups"][0]["name"] == "Office 365 A1 for faculty"


# --- static licence groups -------------------------------------------------


STATIC_FACULTY = {
    "id": "g-a1f",
    "displayName": "Office 365 A1 for faculty",
    "groupTypes": [],
    "assignedLicenses": [{"skuId": "bbbb-2222"}],
}
DYNAMIC_A3 = {
    "id": "g-a3",
    "displayName": "Office 365 A3",
    "groupTypes": ["DynamicMembership"],
    "membershipRule": '(user.extensionAttribute4 -eq "A3")',
    "assignedLicenses": [{"skuId": "aaaa-1111"}],
}


def test_a_static_licence_group_is_read_rather_than_filtered_away() -> None:
    """Filtering the group list to dynamic ones hid a real blocker.

    A static group assigning a licence blocks exactly as hard as a dynamic one.
    Leaving it out of the plan's view did not make it absent from the tenant, it
    made the plan wrong.
    """
    from app.transform.license_roster import describe_dynamic_groups

    described = describe_dynamic_groups([STATIC_FACULTY, DYNAMIC_A3], SUBSCRIBED)
    assert {group["name"]: group["dynamic"] for group in described} == {
        "Office 365 A1 for faculty": False,
        "Office 365 A3": True,
    }


def test_a_static_group_blocks_and_says_its_members_can_be_removed() -> None:
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    groups = describe_dynamic_groups([STATIC_FACULTY, DYNAMIC_A3], SUBSCRIBED)
    plan = plan_group_move(
        target_sku_id="aaaa-1111",
        held_group_ids=["g-a1f"],
        groups=groups,
        current_values={"extension_attribute1": "Staff", "extension_attribute4": ""},
    )
    # The write still applies - it is what joins the A3 group - but nothing
    # about it releases a static membership.
    assert plan["actionable"] is True
    blocker = plan["blocking_groups"][0]
    assert blocker["name"] == "Office 365 A1 for faculty"
    assert blocker["dynamic"] is False


def test_a_static_blocker_is_described_with_the_remedy_that_fits_it() -> None:
    from app.transform.license_roster import describe_dynamic_groups, plan_group_move

    # No group carries the target, so the plan fails - and the description of
    # what is holding the old licence has to distinguish the two group kinds,
    # because "change the attribute" is wrong for a static one.
    groups = describe_dynamic_groups([STATIC_FACULTY], SUBSCRIBED)
    plan = plan_group_move(
        target_sku_id="aaaa-1111", held_group_ids=["g-a1f"], groups=groups
    )
    assert plan["actionable"] is False
    assert "static group" in plan["reason"]
    assert "removed from it directly" in plan["reason"]


def test_only_a_directly_held_licence_graph_named_is_ever_removed() -> None:
    """The swap, for the case a group is not involved at all."""
    from app.transform.license_roster import conflicting_direct_skus

    message = (
        "License assignment failed because service plans "
        "0a4983bb-d3e5-4a09-95d8-b2d0127b3df5,63038b2c-28d0-45f6-bc36-33062963b498 "
        "are mutually exclusive"
    )
    subscribed = [
        {**SUBSCRIBED[0], "servicePlans": [{"servicePlanId": "63038b2c-28d0-45f6-bc36-33062963b498"}]},
        {**SUBSCRIBED[1], "servicePlans": [{"servicePlanId": "0a4983bb-d3e5-4a09-95d8-b2d0127b3df5"}]},
    ]
    direct = conflicting_direct_skus(
        message, subscribed_skus=subscribed, held=[{"skuId": "bbbb-2222"}]
    )
    assert [item["name"] for item in direct] == ["Office 365 A1 for students"]

    # The same licence held through a group is never offered for removal: no
    # user-level call can remove it, however clearly Graph named it.
    inherited = conflicting_direct_skus(
        message,
        subscribed_skus=subscribed,
        held=[{"skuId": "bbbb-2222", "assignedByGroup": "group-1"}],
    )
    assert inherited == []


def test_a_pending_move_says_which_of_the_two_waits_it_is_in() -> None:
    """"Not synced yet" and "rule not evaluated" are different problems.

    One is owed by AD Connect and one by Entra, and at an install whose exports
    are failing the first can last forever — so a single "wait and re-run" hides
    the thing worth acting on.
    """
    groups_payload = [
        {
            "id": "g-a3",
            "displayName": "Office 365 A3 Benefit",
            "groupTypes": ["DynamicMembership"],
            "membershipRule": '(user.extensionAttribute4 -eq "A3")',
            "assignedLicenses": [{"skuId": "aaaa-1111"}],
        }
    ]
    graph = _graph(
        cloud_user={
            "id": "cloud-1",
            "usageLocation": "US",
            "onPremisesExtensionAttributes": {"extensionAttribute4": "A3"},
        },
        states=[],
    )
    graph.iter_dynamic_groups.return_value = groups_payload
    client = MagicMock()
    client.__enter__ = lambda self: client
    client.__exit__ = lambda self, *args: None
    client.find_users_by_student_id.side_effect = lambda campus_id: [_ad_match()]
    client.get_user_detail.return_value = {"extension_attribute4": "A3"}

    service = _service()
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch.object(
        LicenseService, "_ad_client", return_value=client
    ):
        job = service.preview("ID\n202145017\n", sku="aaaa-1111")

    # Graph returns extensionAttribute4 with a lower-case first letter and the
    # rule names it the same way; re-casing either turned a match into a miss.
    assert job.rows[0]["status"] == "GROUP_MOVE_PENDING"
    assert "on-prem and in Entra" in job.rows[0]["details"]

    graph.get_user_by_identity.return_value = {
        "id": "cloud-1",
        "usageLocation": "US",
        "onPremisesExtensionAttributes": {},
        "onPremisesLastSyncDateTime": "2026-08-10T04:55:00Z",
    }
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch.object(
        LicenseService, "_ad_client", return_value=client
    ):
        job = service.preview("ID\n202145017\n", sku="aaaa-1111")
    assert "has not synced yet" in job.rows[0]["details"]
    assert "Sync health" in job.rows[0]["details"]


def test_a_group_carried_licence_is_never_offered_as_a_direct_assignment() -> None:
    """The row that looked READY and was not.

    An account with no conflicting licence, for a licence a dynamic group
    grants, resolved to READY — and a direct assignment there hands out a
    licence the group is about to hand out too, leaving the account holding it
    from two sources.
    """
    graph = _graph(cloud_user={"id": "cloud-1", "usageLocation": "US"}, states=[])
    graph.iter_dynamic_groups.return_value = [
        {
            "id": "g-a3",
            "displayName": "Office 365 A3 Benefit",
            "groupTypes": ["DynamicMembership"],
            "membershipRule": '(user.extensionAttribute4 -eq "A3")',
            "assignedLicenses": [{"skuId": "aaaa-1111"}],
        }
    ]
    client = MagicMock()
    client.__enter__ = lambda self: client
    client.__exit__ = lambda self, *args: None
    client.find_users_by_student_id.side_effect = lambda campus_id: [_ad_match()]
    client.get_user_detail.return_value = {"extension_attribute4": ""}

    service = _service()
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch.object(
        LicenseService, "_ad_client", return_value=client
    ):
        job = service.preview("ID\n202145017\n", sku="aaaa-1111")

    row = job.rows[0]
    assert row["status"] == "NEEDS_GROUP_MOVE"
    assert "extensionAttribute4" in row["details"]
    from app.services.license_service import ASSIGNABLE_STATUSES

    assert row["status"] not in ASSIGNABLE_STATUSES


def test_replace_removes_only_the_directly_held_licence_and_retries_once() -> None:
    """The swap the conflict message had been promising with nothing behind it.

    Only reachable for a directly-assigned blocker, which is the case a group is
    not involved in at all — and the removal list comes from Graph's own refusal
    rather than from a prediction.
    """
    service = _service()
    subscribed = [
        {**SUBSCRIBED[0], "servicePlans": [{"servicePlanId": "63038b2c-28d0-45f6-bc36-33062963b498"}]},
        {**SUBSCRIBED[1], "servicePlans": [{"servicePlanId": "0a4983bb-d3e5-4a09-95d8-b2d0127b3df5"}]},
    ]
    graph = _graph()
    graph.list_subscribed_skus.return_value = subscribed
    graph.get_license_assignment_states.return_value = [{"skuId": "bbbb-2222"}]

    refusal = {
        "status": "FAILED",
        "message": (
            "Request_BadRequest: License assignment failed because service plans "
            "0a4983bb-d3e5-4a09-95d8-b2d0127b3df5,63038b2c-28d0-45f6-bc36-33062963b498 "
            "are mutually exclusive"
        ),
    }
    row = {
        "status": "READY",
        "cloud_id": "cloud-1",
        "user_principal_name": "zander.boyden@mvsu.edu",
    }
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch(
        "app.services.license_service.assign_license_for_user", return_value=refusal
    ):
        job = service.assign([row], sku="aaaa-1111", dry_run=False, replace_conflicting=True)

    graph.assign_license.assert_called_once()
    assert graph.assign_license.call_args.kwargs["add_sku_ids"] == ["aaaa-1111"]
    assert graph.assign_license.call_args.kwargs["remove_sku_ids"] == ["bbbb-2222"]
    assert job.rows[0]["status"] == "REPLACED"
    assert "Office 365 A1 for students" in job.rows[0]["details"]


def test_replace_does_nothing_when_the_blocker_came_from_a_group() -> None:
    service = _service()
    subscribed = [
        {**SUBSCRIBED[0], "servicePlans": [{"servicePlanId": "63038b2c-28d0-45f6-bc36-33062963b498"}]},
        {**SUBSCRIBED[1], "servicePlans": [{"servicePlanId": "0a4983bb-d3e5-4a09-95d8-b2d0127b3df5"}]},
    ]
    graph = _graph()
    graph.list_subscribed_skus.return_value = subscribed
    graph.get_license_assignment_states.return_value = [
        {"skuId": "bbbb-2222", "assignedByGroup": "group-1"}
    ]
    refusal = {
        "status": "FAILED",
        "message": (
            "service plans 0a4983bb-d3e5-4a09-95d8-b2d0127b3df5,"
            "63038b2c-28d0-45f6-bc36-33062963b498 are mutually exclusive"
        ),
    }
    with patch.object(LicenseService, "_graph_client", return_value=graph), patch(
        "app.services.license_service.assign_license_for_user", return_value=refusal
    ):
        job = service.assign(
            [{"status": "READY", "cloud_id": "cloud-1", "user_principal_name": "x@mvsu.edu"}],
            sku="aaaa-1111",
            dry_run=False,
            replace_conflicting=True,
        )
    # No user-level call removes an inherited licence, so there is nothing to
    # retry - and the row keeps the explanation rather than a second failure.
    graph.assign_license.assert_not_called()
    assert job.rows[0]["status"] == "FAILED"
    assert "has to leave that group" in job.rows[0]["details"]
