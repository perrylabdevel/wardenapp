from __future__ import annotations

import base64
import uuid
from unittest.mock import MagicMock, patch

import pytest

from app.audit.logger import AuditLogger
from app.services.user_editor_service import UserEditorService
from app.transform.cloud_check import build_cloud_check_result
from app.transform.sync_link import (
    evaluate_sync_link,
    guid_from_immutable_id,
    immutable_id_from_guid,
)

AD_GUID = "6f2b1c4e-1d3a-4f8b-9c2d-1a2b3c4d5e6f"
AD_ANCHOR = base64.b64encode(uuid.UUID(AD_GUID).bytes_le).decode("ascii")
OTHER_ANCHOR = base64.b64encode(uuid.UUID(int=7).bytes_le).decode("ascii")

ON_PREM = {
    "distinguished_name": "CN=Mikayla Carter,OU=DirsyncTesting OU,DC=mvsu,DC=edu",
    "object_guid": AD_GUID,
    "mail": "mikayla.carter@mvsu.edu",
    "user_principal_name": "mikayla.carter@mvsu.edu",
    "sam_account_name": "mikayla.carter",
}


def cloud(**overrides: object) -> dict[str, object]:
    user = {
        "id": "cloud-id",
        "userPrincipalName": "mikayla.carter@mvsu.edu",
        "mail": "mikayla.carter@mvsu.edu",
        "onPremisesSyncEnabled": False,
        "onPremisesImmutableId": None,
    }
    user.update(overrides)
    return user


def test_immutable_id_round_trips_the_guid() -> None:
    assert immutable_id_from_guid(AD_GUID) == AD_ANCHOR
    assert guid_from_immutable_id(AD_ANCHOR) == AD_GUID
    assert immutable_id_from_guid("not-a-guid") == ""
    assert guid_from_immutable_id("legacy-string-anchor") == ""


def test_consistency_guid_wins_over_object_guid() -> None:
    other = str(uuid.UUID(int=9))
    link = evaluate_sync_link(
        on_prem={**ON_PREM, "ms_ds_consistency_guid": other},
        cloud_user=cloud(),
    )
    assert link["anchor_attribute"] == "mS-DS-ConsistencyGuid"
    assert link["expected_immutable_id"] == immutable_id_from_guid(other)


def test_restored_cloud_object_reports_unlinked_and_fixable() -> None:
    link = evaluate_sync_link(on_prem=ON_PREM, cloud_user=cloud())
    assert link["state"] == "UNLINKED"
    assert link["fixable"] is True
    assert link["linked"] is False
    assert link["expected_immutable_id"] == AD_ANCHOR
    assert any("recycle-bin restore" in line for line in link["details"])


def test_linked_account_is_healthy() -> None:
    link = evaluate_sync_link(
        on_prem=ON_PREM,
        cloud_user=cloud(onPremisesSyncEnabled=True, onPremisesImmutableId=AD_ANCHOR),
    )
    assert link["state"] == "LINKED"
    assert link["linked"] is True
    assert link["fixable"] is False


def test_synced_anchor_mismatch_is_never_auto_fixed() -> None:
    link = evaluate_sync_link(
        on_prem=ON_PREM,
        cloud_user=cloud(onPremisesSyncEnabled=True, onPremisesImmutableId=OTHER_ANCHOR),
    )
    assert link["state"] == "ANCHOR_MISMATCH"
    assert link["fixable"] is False


def test_unlinked_anchor_mismatch_is_repointable() -> None:
    link = evaluate_sync_link(
        on_prem=ON_PREM,
        cloud_user=cloud(onPremisesImmutableId=OTHER_ANCHOR),
    )
    assert link["state"] == "ANCHOR_MISMATCH"
    assert link["fixable"] is True


def test_anchor_already_written_waits_for_a_sync_cycle() -> None:
    link = evaluate_sync_link(
        on_prem=ON_PREM,
        cloud_user=cloud(onPremisesImmutableId=AD_ANCHOR),
    )
    assert link["state"] == "ANCHOR_SET"
    assert link["fixable"] is False
    # Delta is the trap here: the anchor write changed the cloud object, not AD.
    assert any("Initial" in action for action in link["actions"])
    assert any("Diagnose AD Connect" in action for action in link["actions"])


def test_deleted_object_holding_the_anchor_blocks_the_fix() -> None:
    link = evaluate_sync_link(
        on_prem=ON_PREM,
        cloud_user=cloud(),
        deleted_conflicts=[
            {"id": "deleted-id", "on_premises_immutable_id": AD_ANCHOR},
            {"id": "unrelated", "on_premises_immutable_id": OTHER_ANCHOR},
        ],
    )
    assert link["state"] == "ANCHOR_HELD_BY_DELETED"
    assert link["fixable"] is False
    assert [item["id"] for item in link["blocking_deleted"]] == ["deleted-id"]


def test_missing_cloud_object_names_the_sync_gap() -> None:
    link = evaluate_sync_link(on_prem=ON_PREM, cloud_user=None)
    assert link["state"] == "NO_CLOUD_USER"
    assert link["fixable"] is False


def test_out_of_scope_ou_is_only_reported_when_configured() -> None:
    unconfigured = evaluate_sync_link(on_prem=ON_PREM, cloud_user=cloud())
    assert unconfigured["in_sync_scope"] is None
    assert not any("OU scope" in line for line in unconfigured["details"])

    scoped = evaluate_sync_link(
        on_prem=ON_PREM,
        cloud_user=cloud(),
        sync_scope_ous=["OU=process,OU=MVSU Students,DC=mvsu,DC=edu"],
    )
    assert scoped["in_sync_scope"] is False
    assert any("OU scope" in line for line in scoped["details"])

    in_scope = evaluate_sync_link(
        on_prem=ON_PREM,
        cloud_user=cloud(),
        sync_scope_ous=["OU=DirsyncTesting OU,DC=mvsu,DC=edu"],
    )
    assert in_scope["in_sync_scope"] is True
    assert not any("OU scope" in line for line in in_scope["details"])


def test_cloud_only_and_unknown_guid_do_not_claim_a_failure() -> None:
    cloud_only = evaluate_sync_link(
        on_prem={"cloud_only": True, "mail": "someone@mvsu.edu"},
        cloud_user=cloud(),
    )
    assert cloud_only["applicable"] is False

    no_guid = evaluate_sync_link(
        on_prem={**ON_PREM, "object_guid": ""},
        cloud_user=cloud(),
    )
    assert no_guid["applicable"] is False
    assert no_guid["state"] == "NO_ANCHOR_SOURCE"


def test_cloud_check_reports_a_broken_link_as_unhealthy() -> None:
    result = build_cloud_check_result(
        {**ON_PREM, "proxy_diff": {"healthy": True, "entries": []}},
        graph_configured=True,
        cloud_user=cloud(
            proxyAddresses=[
                "SMTP:mikayla.carter@mvsu.edu",
                "smtp:mikayla.carter@mvsu.onmicrosoft.com",
            ],
        ),
        deleted_conflicts=[],
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert result["sync_link"]["state"] == "UNLINKED"
    # Aliases align on both sides; the missing link is the only defect.
    assert result["cloud_proxy_diff"]["healthy"] is True
    assert result["healthy"] is False
    assert any("hard match" in item for item in result["recommendations"])


@patch.object(UserEditorService, "_ad_client")
@patch.object(UserEditorService, "_graph_client")
def test_link_sync_anchor_dry_run_writes_nothing(mock_graph, mock_ad_client, tmp_path) -> None:
    ad = MagicMock()
    ad.__enter__.return_value = ad
    ad.__exit__.return_value = False
    ad.get_user_detail.return_value = dict(ON_PREM)
    mock_ad_client.return_value = ad

    graph = MagicMock()
    graph.get_user_by_identity.return_value = cloud()
    graph.find_deleted_users.return_value = []
    mock_graph.return_value = graph

    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    service.audit = AuditLogger(tmp_path)
    job = service.link_sync_anchor(ON_PREM["distinguished_name"], dry_run=True)

    row = job.rows[0]
    assert row["status"] == "DRY_SYNC_LINK"
    assert row["expected_immutable_id"] == AD_ANCHOR
    graph.set_on_premises_immutable_id.assert_not_called()


@patch.object(UserEditorService, "_ad_client")
@patch.object(UserEditorService, "_graph_client")
def test_link_sync_anchor_live_hard_matches(mock_graph, mock_ad_client, tmp_path) -> None:
    ad = MagicMock()
    ad.__enter__.return_value = ad
    ad.__exit__.return_value = False
    ad.get_user_detail.return_value = dict(ON_PREM)
    mock_ad_client.return_value = ad

    graph = MagicMock()
    graph.get_user_by_identity.return_value = cloud()
    graph.find_deleted_users.return_value = []
    mock_graph.return_value = graph

    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    service.audit = AuditLogger(tmp_path)
    job = service.link_sync_anchor(ON_PREM["distinguished_name"], dry_run=False)

    assert job.rows[0]["status"] == "LINKED"
    graph.set_on_premises_immutable_id.assert_called_once_with("cloud-id", AD_ANCHOR)


@patch.object(UserEditorService, "_ad_client")
@patch.object(UserEditorService, "_graph_client")
def test_link_sync_anchor_refuses_a_synced_account(mock_graph, mock_ad_client, tmp_path) -> None:
    ad = MagicMock()
    ad.__enter__.return_value = ad
    ad.__exit__.return_value = False
    ad.get_user_detail.return_value = dict(ON_PREM)
    mock_ad_client.return_value = ad

    graph = MagicMock()
    graph.get_user_by_identity.return_value = cloud(
        onPremisesSyncEnabled=True,
        onPremisesImmutableId=OTHER_ANCHOR,
    )
    graph.find_deleted_users.return_value = []
    mock_graph.return_value = graph

    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    service.audit = AuditLogger(tmp_path)
    job = service.link_sync_anchor(ON_PREM["distinguished_name"], dry_run=False)

    assert job.rows[0]["status"] == "SKIPPED"
    graph.set_on_premises_immutable_id.assert_not_called()


@patch.object(UserEditorService, "_ad_client")
@patch.object(UserEditorService, "_graph_client")
def test_link_sync_anchor_prefers_the_anchor_the_sync_host_exports(
    mock_graph, mock_ad_client, tmp_path
) -> None:
    ad = MagicMock()
    ad.__enter__.return_value = ad
    ad.__exit__.return_value = False
    ad.get_user_detail.return_value = dict(ON_PREM)
    mock_ad_client.return_value = ad

    graph = MagicMock()
    graph.get_user_by_identity.return_value = cloud()
    graph.find_deleted_users.return_value = []
    mock_graph.return_value = graph

    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    service.audit = AuditLogger(tmp_path)
    # AD Connect exports mS-DS-ConsistencyGuid, which Warden's LDAP read missed.
    service._exported_source_anchor = lambda _dn: {
        "anchor": OTHER_ANCHOR,
        "from": "mS-DS-ConsistencyGuid",
        "error": "",
    }
    job = service.link_sync_anchor(ON_PREM["distinguished_name"], dry_run=False)

    row = job.rows[0]
    assert row["status"] == "LINKED"
    assert row["expected_immutable_id"] == OTHER_ANCHOR
    assert row["warden_immutable_id"] == AD_ANCHOR
    graph.set_on_premises_immutable_id.assert_called_once_with("cloud-id", OTHER_ANCHOR)


def test_link_sync_anchor_requires_an_on_prem_object() -> None:
    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True}
    with pytest.raises(ValueError, match="distinguished_name"):
        service.link_sync_anchor(cloud_id="cloud-id", dry_run=True)
