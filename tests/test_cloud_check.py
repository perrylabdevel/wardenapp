from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.audit.logger import AuditLogger
from app.services.user_editor_service import UserEditorService
from app.transform.cloud_check import build_cloud_check_result, summarize_cloud_drift


@pytest.fixture(autouse=True)
def isolated_audit(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.base.build_audit_logger", lambda *_: AuditLogger(tmp_path))


def test_summarize_cloud_ok_on_prem_drift() -> None:
    healthy, messages = summarize_cloud_drift(
        on_prem_diff={"healthy": False},
        cloud_diff={"healthy": True},
        graph_diff={"healthy": False},
        cloud_user_found=True,
        deleted_conflicts=[],
        exo_verified=True,
    )
    assert healthy is False
    assert any("Cloud aliases look correct" in line for line in messages)


def test_build_cloud_check_result_includes_recommendations() -> None:
    result = build_cloud_check_result(
        {
            "mail": "adriana.gates@mvsu.edu",
            "user_principal_name": "adriana.gates@mvsu.edu",
            "sam_account_name": "adriana.gates",
            "proxy_diff": {
                "healthy": False,
                "current": ["x500:/o=ExchangeLabs/ou=test"],
                "expected": [
                    "SMTP:adriana.gates@mvsu.edu",
                    "smtp:adriana.gates@mvsu.onmicrosoft.com",
                ],
                "entries": [],
            },
        },
        graph_configured=True,
        cloud_user={
            "id": "cloud-id",
            "displayName": "Adriana J Gates",
            "userPrincipalName": "adriana.gates@mvsu.edu",
            "mail": "adriana.gates@mvsu.edu",
            "proxyAddresses": [
                "SMTP:adriana.gates@mvsu.edu",
                "smtp:adriana.gates@mvsu.onmicrosoft.com",
            ],
            "accountEnabled": True,
            "onPremisesSyncEnabled": True,
        },
        deleted_conflicts=[],
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert result["cloud_user"]["user_principal_name"] == "adriana.gates@mvsu.edu"
    assert result["cloud_proxy_diff"]["healthy"] is True
    assert result["healthy"] is False
    assert any("optional" in item.lower() and "on-prem" in item.lower() for item in result["recommendations"])


def test_build_cloud_check_prefers_exo_when_graph_lags() -> None:
    result = build_cloud_check_result(
        {
            "mail": "alyssa.smith@mvsu.edu",
            "user_principal_name": "alyssa.smith@mvsu.edu",
            "sam_account_name": "alyssa.smith",
            "proxy_diff": {"healthy": False, "entries": []},
        },
        graph_configured=True,
        cloud_user={
            "id": "cloud-id",
            "userPrincipalName": "alyssa.smith@mvsu.edu",
            "mail": "alyssa.smith@mvsu.edu",
            "proxyAddresses": [
                "SMTP:alyssa.smith@mvsu.edu",
                "smtp:alyssa.smtih@mvsu.onmicrosoft.com",
            ],
        },
        deleted_conflicts=[],
        onmicrosoft_domain="mvsu.onmicrosoft.com",
        exo_proxy_addresses=[
            "SMTP:alyssa.smith@mvsu.edu",
            "smtp:alyssa.smith@mvsu.onmicrosoft.com",
            "SIP:alyssa.smith@mvsu.edu",
        ],
    )
    assert result["cloud_proxy_source"] == "exo"
    assert result["cloud_proxy_diff"]["healthy"] is True
    assert result["graph_proxy_diff"]["healthy"] is False
    assert any("lags" in m.lower() for m in result["messages"])


@patch.object(UserEditorService, "_ad_client")
@patch.object(UserEditorService, "_graph_client")
def test_user_editor_cloud_check_service(mock_graph, mock_ad_client) -> None:
    ad = MagicMock()
    ad.__enter__.return_value = ad
    ad.__exit__.return_value = False
    ad.get_user_detail.return_value = {
        "mail": "adriana.gates@mvsu.edu",
        "user_principal_name": "adriana.gates@mvsu.edu",
        "sam_account_name": "adriana.gates",
        "proxy_addresses": ["x500:/o=ExchangeLabs/ou=test"],
    }
    mock_ad_client.return_value = ad

    graph = MagicMock()
    graph.get_user_by_identity.return_value = {
        "id": "cloud-id",
        "displayName": "Adriana J Gates",
        "userPrincipalName": "adriana.gates@mvsu.edu",
        "mail": "adriana.gates@mvsu.edu",
        "proxyAddresses": [
            "SMTP:adriana.gates@mvsu.edu",
            "smtp:adriana.gates@mvsu.onmicrosoft.com",
        ],
        "accountEnabled": True,
        "onPremisesSyncEnabled": True,
    }
    graph.find_deleted_users.return_value = []
    mock_graph.return_value = graph

    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True, "cloud_check_enabled": True}
    service.onmicrosoft_domain = "mvsu.onmicrosoft.com"
    result = service.cloud_check("CN=User,DC=mvsu,DC=edu")

    assert result["cloud_proxy_diff"]["healthy"] is True
    assert result["on_prem_proxy_diff"]["healthy"] is False
    graph.get_user_by_identity.assert_called_once()


@patch.object(UserEditorService, "_ad_client")
@patch.object(UserEditorService, "_graph_client")
def test_fix_cloud_alias_dry_run_builds_plan(mock_graph, mock_ad_client, tmp_path) -> None:
    ad = MagicMock()
    ad.__enter__.return_value = ad
    ad.__exit__.return_value = False
    ad.get_user_detail.return_value = {
        "mail": "teresa.jones@mvsu.edu",
        "user_principal_name": "teresa.jones@mvsu.edu",
        "sam_account_name": "teresa.jones",
        "display_name": "Teresa Jones",
        "extension_attribute3": "201247742",
        "proxy_addresses": [],
    }
    mock_ad_client.return_value = ad

    graph = MagicMock()
    graph.get_user_by_identity.return_value = {
        "id": "cloud-id",
        "userPrincipalName": "teresa.jones@mvsu.edu",
        "mail": "teresa.jones@mvsu.edu",
        "proxyAddresses": [
            "SMTP:teresa.jones@mvsu.edu",
            "smtp:tamara.jones@mvsu.onmicrosoft.com",
        ],
    }
    mock_graph.return_value = graph

    service = UserEditorService()
    service.reload_config = lambda: None  # keep the test config + tmp audit dir below
    service.editor_cfg = {"enabled": True, "exo": {"enabled": True, "execution": "manual"}}
    service.onmicrosoft_domain = "mvsu.onmicrosoft.com"
    service.audit = AuditLogger(tmp_path)
    job = service.fix_cloud_alias("CN=User,DC=mvsu,DC=edu", dry_run=True)

    row = job.rows[0]
    assert row["status"] == "DRY_CLOUD_FIX"
    assert row["plan"]["add"] == ["smtp:teresa.jones@mvsu.onmicrosoft.com"]
    assert row["plan"]["remove"] == ["smtp:tamara.jones@mvsu.onmicrosoft.com"]
    assert "Set-Mailbox" in row["script"]


@patch.object(UserEditorService, "_graph_client")
def test_remove_deleted_object_requires_opt_in(mock_graph) -> None:
    service = UserEditorService()
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True, "allow_deleted_object_removal": False}
    with pytest.raises(ValueError, match="disabled"):
        service.remove_deleted_object("some-id", dry_run=True)
