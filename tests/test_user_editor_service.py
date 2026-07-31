from __future__ import annotations

import pytest

from app.audit.logger import AuditLogger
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


def test_live_student_rename_generates_document_and_email_roster(tmp_path) -> None:
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def get_user_detail(self, _user_dn):
            return {
                "given_name": "Jane",
                "surname": "Smith",
                "display_name": "Jane Smith",
                "sam_account_name": "jane.smith",
                "mail": "jane.smith@mvsu.edu",
                "user_principal_name": "jane.smith@mvsu.edu",
                "extension_attribute1": "Student",
                "extension_attribute3": "V00123456",
            }

        def find_user_by_sam(self, _sam):
            return None

        def find_user_by_mail(self, _mail):
            return None

        def update_user_attributes(self, _user_dn, _changes):
            return None

        def rename_user_cn(self, _user_dn, _new_cn):
            return "CN=Jane Doe,OU=Students,DC=mvsu,DC=edu"

    service = UserEditorService()
    service.reload_config = lambda: None
    service.audit = AuditLogger(tmp_path)
    service.editor_cfg = {"enabled": True, "allow_rename": True}
    service.config = {
        "domains": {"student": "mvsu.edu"},
        "sam_account": {"max_length": 20, "suffix_reserve": 3},
        "student_sso_documents": {
            "enabled": True,
            "operations": {"rename": True},
        },
    }
    service._ad_client = lambda: FakeClient()

    job = service.rename_user(
        "CN=Jane Smith,OU=Students,DC=mvsu,DC=edu",
        given_name="Jane",
        surname="Doe",
        dry_run=False,
        heal_proxies=False,
    )

    assert job.rows[0]["status"] == "RENAMED"
    assert job.rows[0]["user_type"] == "student"
    assert job.rows[0]["extension_attribute3"] == "V00123456"
    assert len(job.artifacts) == 1
    assert service.audit.student_sso_zip_path(job.job_id).exists()
    assert (tmp_path / f"{job.job_id}-student-emails-roster.csv").exists()


class FakeAuthPhoneGraph:
    """Graph stub exposing only what the auth phone flow touches."""

    def __init__(self, *, all_methods, preferences, phone_methods):
        self._all_methods = all_methods
        self._preferences = preferences
        self._phone_methods = phone_methods
        self.updates: list[str] = []

    def list_authentication_methods(self, _user_id):
        return self._all_methods

    def get_sign_in_preferences(self, _user_id):
        return self._preferences

    def list_phone_authentication_methods(self, _user_id):
        return self._phone_methods

    def update_phone_authentication_method(self, _user_id, _method_id, *, phone_number, phone_type):
        self.updates.append(phone_number)
        return {}

    def create_phone_authentication_method(self, _user_id, *, phone_number, phone_type):
        self.updates.append(phone_number)
        return {}


def _auth_phone_service(tmp_path, graph):
    service = UserEditorService()
    service.reload_config = lambda: None
    service.audit = AuditLogger(tmp_path)
    service.editor_cfg = {"enabled": True, "auth_phone": {"enabled": True}}
    service._graph_client = lambda **_: graph
    service._resolve_entra_user = lambda _dn, cloud_id="": (
        "cloud-id",
        {"display_name": "Jane Smith", "distinguished_name": "CN=Jane,DC=mvsu,DC=edu"},
    )
    return service


def _phone_only_graph():
    return FakeAuthPhoneGraph(
        all_methods=[
            {"@odata.type": "#microsoft.graph.passwordAuthenticationMethod"},
            {"@odata.type": "#microsoft.graph.phoneAuthenticationMethod"},
        ],
        preferences={"userPreferredMethodForSecondaryAuthentication": "sms"},
        phone_methods=[{"phoneType": "mobile", "phoneNumber": "+1 6625550000"}],
    )


def test_live_auth_phone_blocked_without_risk_acknowledgement(tmp_path) -> None:
    graph = _phone_only_graph()
    service = _auth_phone_service(tmp_path, graph)

    with pytest.raises(ValueError, match="critical"):
        service.set_auth_phone(
            "CN=Jane,DC=mvsu,DC=edu",
            phone_number="6625551212",
            dry_run=False,
        )

    assert graph.updates == []
    assert not list(tmp_path.glob("*.json"))


def test_live_auth_phone_allowed_with_risk_acknowledgement(tmp_path) -> None:
    graph = _phone_only_graph()
    service = _auth_phone_service(tmp_path, graph)

    job = service.set_auth_phone(
        "CN=Jane,DC=mvsu,DC=edu",
        phone_number="6625551212",
        dry_run=False,
        acknowledge_risk=True,
    )

    assert graph.updates == ["+1 6625551212"]
    assert job.rows[0]["status"] == "UPDATED"
    assert job.rows[0]["risk"]["severity"] == "critical"


def test_dry_run_auth_phone_needs_no_acknowledgement_and_reports_risk(tmp_path) -> None:
    graph = _phone_only_graph()
    service = _auth_phone_service(tmp_path, graph)

    job = service.set_auth_phone(
        "CN=Jane,DC=mvsu,DC=edu",
        phone_number="6625551212",
        dry_run=True,
    )

    assert graph.updates == []
    assert job.rows[0]["risk"]["severity"] == "critical"
    assert any("ONLY registered MFA method" in m for m in job.rows[0]["messages"])
