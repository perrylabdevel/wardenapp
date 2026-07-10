from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.services.user_editor_service import UserEditorService


@pytest.fixture
def service() -> UserEditorService:
    svc = UserEditorService()
    svc.editor_cfg = {"enabled": True, "allow_create": True}
    svc.config = {
        "domains": {"student": "mvsu.edu", "staff": "mvsu.edu"},
        "ous": {
            "student": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
            "staff": "OU=process,OU=MVSU Employees,DC=mvsu,DC=edu",
        },
        "defaults": {"extension_attribute1": {"student": "Student", "staff": "Staff"}},
    }
    return svc


@patch.object(UserEditorService, "_ad_client")
def test_get_create_template_from_ad_user(mock_client_ctx, service: UserEditorService) -> None:
    client = MagicMock()
    mock_client_ctx.return_value.__enter__.return_value = client
    client.get_user_detail.return_value = {
        "display_name": "Jane Doe",
        "distinguished_name": "CN=Jane Doe,OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        "given_name": "Jane",
        "surname": "Doe",
        "mail": "jane.doe@mvsu.edu",
        "user_principal_name": "jane.doe@mvsu.edu",
        "extension_attribute1": "Student",
        "ou": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
    }

    result = service.get_create_template(user_dn="CN=Jane Doe,OU=process,OU=MVSU Students,DC=mvsu,DC=edu")

    assert result["defaults"]["user_type"] == "student"
    assert result["defaults"]["use_school_email"] is False
    assert "MVSU Students" in result["defaults"]["target_ou"]
    assert result["source"]["display_name"] == "Jane Doe"


@patch.object(UserEditorService, "get_cloud_user")
def test_get_create_template_staff_with_school_email(mock_get_cloud, service: UserEditorService) -> None:
    mock_get_cloud.return_value = {
        "display_name": "Pat Smith",
        "cloud_id": "cloud-1",
        "given_name": "Pat",
        "surname": "Smith",
        "mail": "psmith@mvsu.edu",
        "user_principal_name": "psmith@mvsu.edu",
        "extension_attribute1": "Staff",
        "ou": "OU=process,OU=MVSU Employees,DC=mvsu,DC=edu",
    }

    result = service.get_create_template(cloud_id="cloud-1")

    assert result["defaults"]["user_type"] == "staff"
    assert result["defaults"]["use_school_email"] is True


def test_get_create_template_requires_identity(service: UserEditorService) -> None:
    with pytest.raises(ValueError, match="distinguished_name or cloud_id"):
        service.get_create_template()
