from __future__ import annotations

import pytest

from app.services.user_editor_service import UserEditorService


def test_validate_updates_rejects_unknown_fields() -> None:
    service = UserEditorService()
    service.editable_fields = ["given_name", "mail"]

    class FakeClient:
        pass

    with pytest.raises(ValueError, match="not editable"):
        service._validate_updates(FakeClient(), "CN=User,DC=test", {"password": "x"})


def test_validate_updates_maps_to_ldap_keys() -> None:
    service = UserEditorService()
    service.editable_fields = ["given_name", "ms_np_allow_dialin"]

    class FakeClient:
        def find_user_by_student_id(self, _):
            return None

        def find_user_by_mail(self, _):
            return None

        def find_user_by_sam(self, _):
            return None

    changes = service._validate_updates(
        FakeClient(),
        "CN=User,DC=test",
        {"given_name": "Teresa", "ms_np_allow_dialin": True},
    )
    assert changes == {"givenName": "Teresa", "msNPAllowDialin": True}


def test_validate_updates_skips_empty_strings() -> None:
    service = UserEditorService()
    service.editable_fields = [
        "given_name",
        "surname",
        "mail",
        "extension_attribute1",
        "extension_attribute3",
        "ms_np_allow_dialin",
    ]

    class FakeClient:
        def find_user_by_student_id(self, _):
            return None

        def find_user_by_mail(self, _):
            return None

        def find_user_by_sam(self, _):
            return None

    changes = service._validate_updates(
        FakeClient(),
        "CN=AAD,DC=mvsu,DC=edu",
        {
            "given_name": "",
            "surname": "",
            "mail": "",
            "extension_attribute1": "Service",
            "extension_attribute3": "SERVICE:aad",
            "ms_np_allow_dialin": False,
        },
    )
    assert changes == {
        "extensionAttribute1": "Service",
        "extensionAttribute3": "SERVICE:aad",
        "msNPAllowDialin": False,
    }
