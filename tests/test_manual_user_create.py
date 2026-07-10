from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.services.user_editor_service import UserEditorService


@pytest.fixture
def service() -> UserEditorService:
    svc = UserEditorService()
    svc.editor_cfg = {**svc.editor_cfg, "enabled": True, "allow_create": True}
    return svc


@patch("app.services.import_service.ImportService")
def test_plan_manual_create_ready(mock_import_cls, service: UserEditorService) -> None:
    import_service = MagicMock()
    mock_import_cls.return_value = import_service
    import_service.preview_rows.return_value = (
        [
            {
                "action": "CREATE",
                "status": "READY",
                "display_name": "Jane Doe",
                "sam_account_name": "jane.doe",
                "mail": "jane.doe@mvsu.edu",
                "user_principal_name": "jane.doe@mvsu.edu",
                "target_ou": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
                "messages": ["No matching account in AD — safe to create"],
                "flags": [],
            }
        ],
        [],
    )

    result = service.plan_manual_create(
        user_type="student",
        given_name="Jane",
        surname="Doe",
        student_id="201234567",
        ucid="UC123",
    )

    assert result["can_create"] is True
    assert result["planned_row"]["sam_account_name"] == "jane.doe"
    import_service.preview_rows.assert_called_once()


@patch("app.services.import_service.ImportService")
def test_plan_manual_create_duplicate_id(mock_import_cls, service: UserEditorService) -> None:
    import_service = MagicMock()
    mock_import_cls.return_value = import_service
    import_service.preview_rows.return_value = (
        [
            {
                "action": "SKIP",
                "status": "DUPLICATE_ID",
                "messages": ["ID already exists in Active Directory"],
                "flags": ["ID_EXISTS_IN_AD"],
            }
        ],
        [],
    )

    result = service.plan_manual_create(
        user_type="student",
        given_name="Jane",
        surname="Doe",
        student_id="201234567",
    )

    assert result["can_create"] is False


@patch("app.services.import_service.dicts_to_planned_users")
@patch("app.services.import_service.ImportService")
def test_create_manual_user_dry_run(mock_import_cls, mock_dicts, service: UserEditorService) -> None:
    import_service = MagicMock()
    mock_import_cls.return_value = import_service
    mock_dicts.return_value = [MagicMock()]
    job = MagicMock()
    job.licensing = None
    import_service.execute_import.return_value = job

    planned_row = {
        "action": "CREATE",
        "status": "READY",
        "student_id": "201234567",
        "given_name": "Jane",
        "surname": "Doe",
    }
    result = service.create_manual_user(planned_row=planned_row, dry_run=True)

    assert result is job
    import_service.execute_import.assert_called_once()
    kwargs = import_service.execute_import.call_args.kwargs
    assert kwargs["run_type"] == "user_create"
    assert kwargs["dry_run"] is True


def test_create_manual_user_blocks_skip_action(service: UserEditorService) -> None:
    with pytest.raises(ValueError, match="collision"):
        service.create_manual_user(
            planned_row={"action": "SKIP", "status": "NEEDS_REVIEW", "messages": ["Mail exists"]},
            dry_run=True,
        )
