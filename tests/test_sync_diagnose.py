from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from app.services.user_editor_service import UserEditorService
from app.transform.sync_diagnose import (
    evaluate_connector_scope,
    interpret_diagnostics,
    parse_diagnostics,
)

DN = "CN=Mikayla Carter,OU=DirsyncTesting OU,DC=mvsu,DC=edu"


class _AdHasDn:
    """An AD client that knows DN — diagnose_sync refuses a DN AD does not have."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def find_user_by_dn(self, dn):
        return MagicMock(dn=DN) if dn.lower() == DN.lower() else None


def payload(**overrides: object) -> dict[str, object]:
    base = {
        "SyncCycleEnabled": True,
        "StagingModeEnabled": False,
        "SyncCycleInProgress": False,
        "Connectors": [
            {
                "Name": "mvsu.edu",
                "Type": "AD",
                "LastRunProfile": "Delta Import",
                "LastRunResult": "success",
                "LastRunTime": "2026-08-05 09:00:00",
            }
        ],
        "Object": {
            "ConnectorName": "mvsu.edu",
            "DistinguishedName": DN,
            "IsConnector": True,
            "IsPlaceHolder": False,
            "CloudFiltered": "",
            "ConnectedMVObjectId": "6f2b1c4e-0000-0000-0000-000000000000",
        },
        "ObjectError": "",
    }
    base.update(overrides)
    return base


def titles(result: dict[str, object]) -> list[str]:
    return [item["title"] for item in result["findings"]]


def test_parse_diagnostics_tolerates_junk() -> None:
    assert parse_diagnostics("") == {}
    assert parse_diagnostics("WARNING: module loaded") == {}
    assert parse_diagnostics(json.dumps([{"SyncCycleEnabled": True}]))["SyncCycleEnabled"] is True


def test_staging_mode_is_the_first_blocker() -> None:
    result = interpret_diagnostics(payload(StagingModeEnabled=True), distinguished_name=DN)
    assert result["blocked"] is True
    assert titles(result)[0] == "AD Connect is in staging mode"


def test_object_missing_from_connector_space_points_at_the_ou_filter() -> None:
    result = interpret_diagnostics(payload(Object=None), distinguished_name=DN)
    assert result["blocked"] is True
    assert "The AD object is not in the connector space" in titles(result)


def test_cloud_filtered_object_is_named_as_a_sync_rule() -> None:
    obj = {**payload()["Object"], "CloudFiltered": "True"}
    result = interpret_diagnostics(payload(Object=obj), distinguished_name=DN)
    assert "A sync rule filters this object out" in titles(result)


def test_imported_but_unjoined_object_needs_a_full_sync() -> None:
    obj = {**payload()["Object"], "IsConnector": False, "ConnectedMVObjectId": ""}
    result = interpret_diagnostics(payload(Object=obj), distinguished_name=DN)
    assert "Imported, but not joined to a metaverse object" in titles(result)
    assert any("Initial" in item["action"] for item in result["findings"])


def test_export_errors_are_surfaced_from_run_history_not_just_the_last_run() -> None:
    result = interpret_diagnostics(
        payload(
            # The most recent run is a clean import — the export that failed
            # earlier is the one that matters.
            RunErrors=[
                {
                    "Connector": "mvsu.onmicrosoft.com - AAD",
                    "RunProfile": "Export",
                    "Result": "completed-export-errors",
                    "StartDate": "2026-08-05 09:05:00",
                }
            ],
        ),
        distinguished_name=DN,
    )
    finding = next(item for item in result["findings"] if "completed-export-errors" in item["title"])
    assert finding["severity"] == "blocker"
    assert "hard match that cannot be applied" in finding["detail"]


def test_repeated_run_errors_are_reported_once_per_connector_and_result() -> None:
    run = {
        "Connector": "mvsu.edu",
        "RunProfile": "Delta Import",
        "Result": "completed-discovery-errors",
        "StartDate": "2026-08-05 09:05:00",
    }
    result = interpret_diagnostics(payload(RunErrors=[run, run, run]), distinguished_name=DN)
    matching = [item for item in result["findings"] if "completed-discovery-errors" in item["title"]]
    assert len(matching) == 1
    assert matching[0]["severity"] == "warning"


def test_an_anchor_mismatch_against_the_exported_attribute_is_a_blocker() -> None:
    result = interpret_diagnostics(
        payload(
            SourceAnchorAttribute="mS-DS-ConsistencyGuid",
            AdObjectGuidAnchor="ag+3KWk7QEGvt4OJlM3jsw==",
            AdConsistencyAnchor="ZZZZZZZZZZZZZZZZZZZZZZ==",
        ),
        cloud_immutable_id="ag+3KWk7QEGvt4OJlM3jsw==",
        distinguished_name=DN,
    )
    assert result["blocked"] is True
    finding = result["findings"][0]
    assert finding["title"] == "AD Connect exports a different anchor than Entra holds"
    assert "mS-DS-ConsistencyGuid" in finding["detail"]
    assert result["source_anchor"]["matches"] is False


def test_an_empty_consistency_guid_falls_back_to_object_guid() -> None:
    result = interpret_diagnostics(
        payload(
            SourceAnchorAttribute="mS-DS-ConsistencyGuid",
            AdObjectGuidAnchor="ag+3KWk7QEGvt4OJlM3jsw==",
            AdConsistencyAnchor="",
        ),
        cloud_immutable_id="ag+3KWk7QEGvt4OJlM3jsw==",
        distinguished_name=DN,
    )
    assert result["source_anchor"]["matches"] is True
    assert result["source_anchor"]["exported_from"] == "objectGUID"
    assert "The exported anchor matches Entra" in titles(result)


def test_anchor_comparison_is_skipped_when_the_ad_read_failed() -> None:
    result = interpret_diagnostics(
        payload(AdReadError="Access is denied"),
        cloud_immutable_id="ag+3KWk7QEGvt4OJlM3jsw==",
        distinguished_name=DN,
    )
    assert "The AD object could not be read on the sync host" in titles(result)
    assert result["source_anchor"]["known"] is False


def test_healthy_object_with_anchor_set_names_the_delta_trap() -> None:
    result = interpret_diagnostics(
        payload(),
        sync_link_state="ANCHOR_SET",
        distinguished_name=DN,
    )
    assert result["blocked"] is False
    assert "The object is imported and joined" in titles(result)
    assert "A delta cycle will not pick this up" in titles(result)


def test_delta_trap_is_not_added_when_a_blocker_explains_it() -> None:
    result = interpret_diagnostics(
        payload(Object=None),
        sync_link_state="ANCHOR_SET",
        distinguished_name=DN,
    )
    assert "A delta cycle will not pick this up" not in titles(result)


def test_lookup_failure_is_reported_without_claiming_scope() -> None:
    result = interpret_diagnostics(
        payload(Object=None, ObjectError="Access denied"),
        distinguished_name=DN,
    )
    assert "Connector-space lookup failed" in titles(result)
    assert "The AD object is not in the connector space" not in titles(result)
    assert result["partial"] is True


PIPE_ERROR = (
    "There was no endpoint listening at net.pipe://localhost/ADSyncManagement that could "
    "accept the message."
)


def test_pipe_failure_with_a_stopped_service_names_the_service() -> None:
    result = interpret_diagnostics(
        payload(
            Object=None,
            ObjectError=PIPE_ERROR,
            AdSyncServiceStatus="Stopped",
            RunHost="MVSU-AZURE",
            Elevated=True,
        ),
        distinguished_name=DN,
    )
    finding = result["findings"][0]
    assert finding["title"] == "The ADSync service is not running"
    assert "MVSU-AZURE" in finding["action"]


def test_pipe_failure_on_a_machine_without_adsync_names_the_wrong_host() -> None:
    result = interpret_diagnostics(
        payload(
            Object=None,
            ObjectError=PIPE_ERROR,
            AdSyncServiceStatus="NotInstalled",
            RunHost="AN1-IT-TECH",
            Elevated=True,
        ),
        distinguished_name=DN,
    )
    finding = result["findings"][0]
    assert "not the AD Connect server" in finding["detail"]
    assert "winrm_host" in finding["action"]


def test_pipe_failure_without_elevation_says_so() -> None:
    result = interpret_diagnostics(
        payload(
            Object=None,
            ObjectError=PIPE_ERROR,
            AdSyncServiceStatus="Running",
            RunHost="MVSU-AZURE",
            RunAs="MVSU\\svc-warden",
            Elevated=False,
        ),
        distinguished_name=DN,
    )
    finding = result["findings"][0]
    assert finding["title"] == "The session is not elevated"
    assert "svc-warden" in finding["detail"]


def ad_connector(included: list[str], excluded: list[str] | None = None) -> dict[str, object]:
    return {
        "Name": "mvsu.edu",
        "Type": "AD",
        "LastRunResult": "success",
        "Partitions": [
            {
                "DN": "DC=mvsu,DC=edu",
                "Selected": True,
                "Included": included,
                "Excluded": excluded or [],
            }
        ],
    }


def test_scope_is_read_from_the_connector_partition() -> None:
    scope = evaluate_connector_scope([ad_connector(["OU=DirsyncTesting OU,DC=mvsu,DC=edu"])], DN)
    assert scope == {
        "known": True,
        "in_scope": True,
        "reason": "container_filter",
        "connector": "mvsu.edu",
        "partition": "DC=mvsu,DC=edu",
        "container": "OU=DirsyncTesting OU,DC=mvsu,DC=edu",
    }


def test_an_inclusion_list_that_misses_the_dn_puts_it_out_of_scope() -> None:
    scope = evaluate_connector_scope(
        [ad_connector(["OU=process,OU=MVSU Students,DC=mvsu,DC=edu"])], DN
    )
    assert scope["in_scope"] is False
    assert scope["container"] == ""


def test_an_empty_inclusion_list_means_the_whole_partition_syncs() -> None:
    scope = evaluate_connector_scope([ad_connector([])], DN)
    assert scope["in_scope"] is True


def test_the_most_specific_container_wins_over_a_broader_one() -> None:
    connector = ad_connector(
        ["DC=mvsu,DC=edu"],
        excluded=["OU=DirsyncTesting OU,DC=mvsu,DC=edu"],
    )
    assert evaluate_connector_scope([connector], DN)["in_scope"] is False

    reversed_specificity = ad_connector(
        ["OU=DirsyncTesting OU,DC=mvsu,DC=edu"],
        excluded=["DC=mvsu,DC=edu"],
    )
    assert evaluate_connector_scope([reversed_specificity], DN)["in_scope"] is True


def test_a_deselected_partition_beats_the_container_filter() -> None:
    connector = ad_connector(["OU=DirsyncTesting OU,DC=mvsu,DC=edu"])
    connector["Partitions"][0]["Selected"] = False
    scope = evaluate_connector_scope([connector], DN)
    assert scope["in_scope"] is False
    assert scope["reason"] == "partition_not_selected"

    result = interpret_diagnostics(payload(Connectors=[connector]), distinguished_name=DN)
    assert titles(result)[0] == "The domain partition is not selected on the connector"


def test_a_stale_dn_invalidates_the_object_level_answers() -> None:
    result = interpret_diagnostics(
        payload(Object=None, AdReadError="Cannot find an object with identity: 'CN=...'"),
        distinguished_name=DN,
    )
    finding = result["findings"][0]
    assert finding["title"] == "The distinguished name does not resolve in AD"
    assert finding["severity"] == "blocker"


def test_scope_is_unknown_without_partition_data() -> None:
    scope = evaluate_connector_scope([{"Name": "mvsu.onmicrosoft.com - AAD", "Type": "Extensible2"}], DN)
    assert scope["known"] is False


def test_out_of_scope_ou_is_a_blocker_even_when_the_object_query_failed() -> None:
    result = interpret_diagnostics(
        payload(
            Object=None,
            ObjectError=PIPE_ERROR,
            AdSyncServiceStatus="Running",
            Elevated=True,
            Connectors=[ad_connector(["OU=process,OU=MVSU Students,DC=mvsu,DC=edu"])],
        ),
        distinguished_name=DN,
    )
    assert result["blocked"] is True
    assert titles(result)[0] == "The OU is outside the connector's sync scope"
    assert result["connector_scope"]["in_scope"] is False


def test_in_scope_ou_is_confirmed_rather_than_assumed() -> None:
    result = interpret_diagnostics(
        payload(Connectors=[ad_connector(["OU=DirsyncTesting OU,DC=mvsu,DC=edu"])]),
        sync_link_state="ANCHOR_SET",
        distinguished_name=DN,
    )
    assert "The OU is inside the connector's sync scope" in titles(result)
    assert result["blocked"] is False


def test_missing_object_with_good_scope_does_not_blame_the_ou_filter() -> None:
    result = interpret_diagnostics(
        payload(Object=None, Connectors=[ad_connector([])]),
        distinguished_name=DN,
    )
    finding = next(
        item for item in result["findings"] if item["title"].endswith("not in the connector space")
    )
    assert "even though its OU is in scope" in finding["detail"]
    assert "OU filter" not in finding["action"]


def test_the_ad_connectors_error_wins_over_another_connectors() -> None:
    result = interpret_diagnostics(
        payload(
            Object=None,
            ObjectError=PIPE_ERROR,
            ObjectErrors=[
                {"Connector": "mvsu.onmicrosoft.com - AAD", "Type": "Extensible2", "Error": PIPE_ERROR},
                {"Connector": "mvsu.edu", "Type": "AD", "Error": "The object was not found."},
            ],
            Connectors=[ad_connector([])],
        ),
        distinguished_name=DN,
    )
    # The AD connector reached the engine and found nothing — that is the answer,
    # not the endpoint failure the other connector reported first.
    assert "The AD object is not in the connector space" in titles(result)
    assert result["partial"] is False
    assert not any("management endpoint" in title for title in titles(result))


def test_a_not_found_lookup_is_an_answer_not_a_failure() -> None:
    result = interpret_diagnostics(
        payload(Object=None, ObjectError="Cannot find an object with DN ..."),
        distinguished_name=DN,
    )
    assert "The AD object is not in the connector space" in titles(result)
    assert result["partial"] is False


def test_pipe_failure_with_a_healthy_service_does_not_blame_adsyncadmins() -> None:
    result = interpret_diagnostics(
        payload(
            Object=None,
            ObjectError=PIPE_ERROR,
            AdSyncServiceStatus="Running",
            RunHost="MVSU-AZURE",
            Elevated=True,
        ),
        distinguished_name=DN,
    )
    finding = next(
        item for item in result["findings"] if item["title"].startswith("AD Connect's management")
    )
    assert "not an ADSyncAdmins problem" in finding["detail"]
    assert "restart" in finding["action"].lower()


@patch("app.ad.sync.diagnose_object_sync")
def test_diagnose_sync_service_requires_adsync_enabled(mock_diagnose) -> None:
    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    service.config = {"adsync": {"enabled": False}}
    with pytest.raises(ValueError, match="disabled"):
        service.diagnose_sync(DN)
    mock_diagnose.assert_not_called()


@patch.object(UserEditorService, "cloud_check")
def test_diagnose_sync_service_interprets_the_payload(mock_cloud_check) -> None:
    mock_cloud_check.return_value = {"sync_link": {"state": "ANCHOR_SET"}}
    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    service.config = {"adsync": {"enabled": True, "execution": "winrm", "winrm_host": "MVSU-AZURE"}}
    service.settings = MagicMock(ad_bind_user="svc", ad_bind_password="pw")
    service._ad_client = lambda: _AdHasDn()

    with patch(
        "app.ad.sync.diagnose_object_sync",
        return_value={"raw": json.dumps(payload(Object=None)), "target_host": "MVSU-AZURE"},
    ) as mock_diagnose:
        result = service.diagnose_sync(DN)

    mock_diagnose.assert_called_once()
    assert result["blocked"] is True
    assert result["sync_link_state"] == "ANCHOR_SET"
    assert result["target_host"] == "MVSU-AZURE"


@patch.object(UserEditorService, "cloud_check", side_effect=RuntimeError("graph down"))
def test_diagnose_sync_survives_a_failing_cloud_check(mock_cloud_check) -> None:
    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    service.config = {"adsync": {"enabled": True, "execution": "local"}}
    service.settings = MagicMock(ad_bind_user="svc", ad_bind_password="pw")
    service._ad_client = lambda: _AdHasDn()

    with patch(
        "app.ad.sync.diagnose_object_sync",
        return_value={"raw": json.dumps(payload()), "target_host": "MVSU-AZURE"},
    ):
        result = service.diagnose_sync(DN)

    assert result["sync_link_state"] == ""
    assert "The object is imported and joined" in titles(result)


def test_an_endpoint_failure_is_never_reported_as_a_missing_object() -> None:
    # The WCF pipe error carries an inner "the system cannot find the file
    # specified", which must not read as "no such object" — it did, and the
    # object was in the connector space the whole time.
    result = interpret_diagnostics(
        payload(
            Object=None,
            ObjectError=(
                "There was no endpoint listening at net.pipe://localhost/ADSyncManagement that "
                "could accept the message. See InnerException: The system cannot find the file "
                "specified."
            ),
            AdSyncServiceStatus="Running",
            Elevated=True,
        ),
        distinguished_name=DN,
    )
    assert "The AD object is not in the connector space" not in titles(result)
    assert result["partial"] is True


def test_a_disconnector_points_at_the_sync_rule_preview() -> None:
    obj = {**payload()["Object"], "IsConnector": False, "ConnectedMVObjectId": ""}
    result = interpret_diagnostics(payload(Object=obj), distinguished_name=DN)
    finding = next(item for item in result["findings"] if item["title"].startswith("Imported, but"))
    assert "disconnector" in finding["detail"]
    assert "Preview" in finding["action"]


def test_admin_description_filter_is_caught_from_ldap() -> None:
    result = interpret_diagnostics(
        payload(Object=None, AdminDescription="User_abc123"),
        distinguished_name=DN,
    )
    finding = result["findings"][0]
    assert finding["title"] == "adminDescription filters this object out of sync"
    assert "User_abc123" in finding["detail"]


def test_a_normal_admin_description_is_not_flagged() -> None:
    result = interpret_diagnostics(
        payload(AdminDescription="Test account for dirsync"),
        distinguished_name=DN,
    )
    assert not any("adminDescription" in title for title in titles(result))


def test_a_missing_sam_account_name_is_caught() -> None:
    result = interpret_diagnostics(payload(SamAccountName=""), distinguished_name=DN)
    assert "The object has no sAMAccountName" in titles(result)


def test_unconfirmed_changes_on_a_connector_are_a_blocker() -> None:
    connectors = [
        {"Name": "mvsu.edu", "Type": "AD", "PendingExports": 0},
        {"Name": "mvsu.onmicrosoft.com - AAD", "Type": "Extensible2", "PendingExports": 3},
    ]
    result = interpret_diagnostics(payload(Connectors=connectors), distinguished_name=DN)
    finding = next(item for item in result["findings"] if "unconfirmed" in item["title"])
    assert finding["severity"] == "blocker"
    assert "mvsu.onmicrosoft.com - AAD" in finding["title"]
    assert "Delta Import" in finding["action"]


def test_unavailable_pending_counts_are_not_reported_as_clean() -> None:
    # -1 is "the statistics call did not answer", not "nothing pending".
    connectors = [{"Name": "mvsu.edu", "Type": "AD", "PendingExports": -1}]
    result = interpret_diagnostics(payload(Connectors=connectors), distinguished_name=DN)
    assert not any("unconfirmed" in title for title in titles(result))


def test_a_connector_that_cannot_run_outranks_every_account_finding() -> None:
    result = interpret_diagnostics(
        payload(
            # An account-level blocker is present too, and must not lead.
            Object={**payload()["Object"], "IsConnector": False, "ConnectedMVObjectId": ""},
            RunErrors=[
                {
                    "Connector": "mvsu.onmicrosoft.com - AAD",
                    "RunProfile": "Delta Import",
                    "Result": "stopped-server-down",
                    "StartDate": "2026-08-05 21:49:15",
                },
                {
                    "Connector": "mvsu.onmicrosoft.com - AAD",
                    "RunProfile": "Full Import",
                    "Result": "stopped-extension-dll-exception",
                    "StartDate": "2026-08-05 21:40:22",
                },
            ],
        ),
        distinguished_name=DN,
    )
    assert result["connector_down"] is True
    assert titles(result)[0].startswith("CONNECTOR DOWN")
    assert "nothing syncs for anyone" in result["findings"][0]["detail"]


def test_object_level_run_errors_are_still_reported_normally() -> None:
    result = interpret_diagnostics(
        payload(
            RunErrors=[
                {
                    "Connector": "mvsu.edu",
                    "RunProfile": "Export",
                    "Result": "completed-export-errors",
                    "StartDate": "2026-08-05 21:53:41",
                }
            ],
        ),
        distinguished_name=DN,
    )
    assert result["connector_down"] is False
    assert any("completed-export-errors" in title for title in titles(result))
