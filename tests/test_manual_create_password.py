"""An operator-chosen password on a manual create.

Reported from the live install: a vendor account could not be created at all.
Warden derives an account's first password from its campus ID, and the vendor
convention puts the person's own name in that ID — `VENDOR:hailey.estrada` —
so the password contained the sAMAccountName and Active Directory's complexity
rule refused it. No length, no retry and no ID formatting could fix that: the
password had to stop being derived from the ID.

The import path is untouched. `dicts_to_planned_users` still regenerates and
still refuses a password from the client, because import rows come from a
spreadsheet nobody reads one at a time. This overrides the result afterwards,
on the single-account path where a human is looking at the form.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

BASE_DN = "DC=mvsu,DC=edu"
TYPED = "Faroralepi46"


def _service(*, editor_cfg: dict | None = None):
    from app.services import user_editor_service as module

    service = module.UserEditorService.__new__(module.UserEditorService)
    service.config = {}
    service.reload_config = lambda: None
    service.editor_cfg = {"enabled": True, "allow_create": True, **(editor_cfg or {})}
    return service


def _planned_row() -> dict:
    return {
        "action": "CREATE",
        "status": "CREATE",
        "student_id": "VENDOR:hailey.estrada",
        "given_name": "Holly",
        "surname": "Estrada",
        "sam_account_name": "hailey.estrada",
        "display_name": "Hailey Estrada",
        "messages": [],
    }


def _run(service, monkeypatch, **kwargs):
    """Drive create_manual_user, capturing the PlannedUser list it executes."""
    import app.services.import_service as import_module

    captured: dict = {}

    def fake_dicts_to_planned_users(rows):
        user = MagicMock()
        user.password = "VENDOR:hailey.estrada@HE"
        captured["users"] = [user]
        return captured["users"]

    import_service = MagicMock()
    import_service.execute_import.side_effect = lambda users, **kw: captured.setdefault(
        "executed", users
    ) and MagicMock() or MagicMock(rows=[], summary={})

    monkeypatch.setattr(import_module, "ImportService", lambda *a, **k: import_service)
    monkeypatch.setattr(import_module, "dicts_to_planned_users", fake_dicts_to_planned_users)

    service.create_manual_user(planned_row=_planned_row(), dry_run=False, **kwargs)
    return captured


def test_a_typed_password_is_the_one_that_reaches_ad(monkeypatch) -> None:
    captured = _run(_service(), monkeypatch, password=TYPED)
    assert captured["users"][0].password == TYPED


def test_no_password_keeps_the_generated_one(monkeypatch) -> None:
    """The default is unchanged: blank means the formula, as before."""
    captured = _run(_service(), monkeypatch)
    assert captured["users"][0].password == "VENDOR:hailey.estrada@HE"


def test_a_blank_string_is_not_an_override(monkeypatch) -> None:
    """Whitespace is not a password — it must not blank the generated one."""
    captured = _run(_service(), monkeypatch, password="   ")
    assert captured["users"][0].password == "VENDOR:hailey.estrada@HE"


def test_a_short_typed_password_is_refused_before_anything_is_written(monkeypatch) -> None:
    service = _service(editor_cfg={"password_min_length": 12})
    with pytest.raises(ValueError, match="at least 12"):
        _run(service, monkeypatch, password="short")


def test_the_request_model_carries_the_password_and_defaults_to_none() -> None:
    from app.api.routes import UserCreateRequest

    assert UserCreateRequest(planned_row={"action": "CREATE"}).password == ""
    request = UserCreateRequest(planned_row={"action": "CREATE"}, password=TYPED)
    assert request.password == TYPED


def test_the_password_never_reaches_a_job_row() -> None:
    """`PlannedUser.to_dict()` is what a job row is built from.

    The rule the typed password inherits: import has always kept its generated
    passwords out of rows, reports and responses, and an operator-chosen one is
    no different.
    """
    import dataclasses

    from app.transform.planner import PlannedUser, RowStatus

    fields = {f.name for f in dataclasses.fields(PlannedUser)}
    assert "password" in fields, "the field moved; this test needs rewriting"

    sample = {name: "" for name in fields}
    sample.update(
        {
            "source_file": "manual",
            "line_number": 1,
            "student_id": "V1",
            "user_type": "staff",
            "status": RowStatus.READY,
            "flags": [],
            "messages": [],
            "ad_candidates": [],
            "ms_np_allow_dialin": True,
        }
    )
    user = PlannedUser(**sample)
    user.password = TYPED
    assert TYPED not in repr(user.to_dict())


def test_the_import_path_still_refuses_a_client_password() -> None:
    """The rule this change deliberately did not touch."""
    from app.services.import_service import dicts_to_planned_users

    rows = [
        {
            "student_id": "201247742",
            "user_type": "student",
            "given_name": "Holly",
            "surname": "Estrada",
            "display_name": "Hailey Estrada",
            "sam_account_name": "hailey.estrada",
            "user_principal_name": "hailey.estrada@mvsu.edu",
            "mail": "hailey.estrada@mvsu.edu",
            "target_ou": f"OU=process,{BASE_DN}",
            "extension_attribute1": "Student",
            "extension_attribute3": "201247742",
            "extension_attribute9": "",
            "usage_location": "US",
            "action": "CREATE",
            "status": "READY",
            "source_file": "x.csv",
            "line_number": 1,
            "password": "Attacker-Chosen-1",
        }
    ]
    planned = dicts_to_planned_users(rows)
    assert planned[0].password == "201247742@HE"
