from __future__ import annotations

from app.transform.source_parser import SourceRow
from app.transform.planner import RowStatus
from app.transform.reconcile import RowAction, _suggest_action_and_status, default_action


def _row(**kwargs: str) -> SourceRow:
    defaults = {
        "source_file": "test.csv",
        "line_number": 2,
        "term": "",
        "student_id": "V00195726",
        "fname": "John",
        "lname": "Doe",
        "ucid": "ucid-1",
        "school_email": "john.doe@mvsu.edu",
    }
    defaults.update(kwargs)
    return SourceRow(**defaults)


def test_id_mismatch_suggests_update() -> None:
    from app.ad.client import ADUserSummary

    ad_mail = ADUserSummary(
        dn="CN=Old User,DC=mvsu,DC=edu",
        sam_account_name="john.doe",
        user_principal_name="john.doe@mvsu.edu",
        mail="john.doe@mvsu.edu",
        extension_attribute3="201943710",
    )
    action, status, flags, _messages = _suggest_action_and_status(
        row=_row(),
        ad_by_id=None,
        ad_by_mail=ad_mail,
        ad_by_sam=None,
        target_email="john.doe@mvsu.edu",
        sam_account_name="john.doe",
    )
    assert action == RowAction.UPDATE
    assert status == RowStatus.NEEDS_REVIEW
    assert "ID_MISMATCH" in flags
    assert default_action(action) == RowAction.SKIP


def test_existing_id_suggests_skip() -> None:
    from app.ad.client import ADUserSummary

    ad_id = ADUserSummary(
        dn="CN=John Doe,DC=mvsu,DC=edu",
        sam_account_name="john.doe",
        user_principal_name="john.doe@mvsu.edu",
        mail="john.doe@mvsu.edu",
        extension_attribute3="V00195726",
    )
    action, status, _flags, _messages = _suggest_action_and_status(
        row=_row(),
        ad_by_id=ad_id,
        ad_by_mail=None,
        ad_by_sam=None,
        target_email="john.doe@mvsu.edu",
        sam_account_name="john.doe",
    )
    assert action == RowAction.SKIP
    assert status == RowStatus.DUPLICATE_ID


def test_clean_row_suggests_create() -> None:
    action, status, _flags, _messages = _suggest_action_and_status(
        row=_row(),
        ad_by_id=None,
        ad_by_mail=None,
        ad_by_sam=None,
        target_email="john.doe@mvsu.edu",
        sam_account_name="john.doe",
    )
    assert action == RowAction.CREATE
    assert status == RowStatus.READY
    assert default_action(action) == RowAction.CREATE


def test_default_action_skips_update_and_link() -> None:
    assert default_action(RowAction.UPDATE) == RowAction.SKIP
    assert default_action(RowAction.LINK) == RowAction.SKIP
    assert default_action(RowAction.CREATE) == RowAction.CREATE
    assert default_action(RowAction.SKIP) == RowAction.SKIP
