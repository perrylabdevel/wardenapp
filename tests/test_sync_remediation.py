"""Unit tests for guided sync remediation playbooks."""

from __future__ import annotations

from app.transform.sync_remediation import (
    build_plan,
    build_questions,
    detect_scenario,
    questions_complete,
)


def test_detect_pending_exports() -> None:
    row = {"category": "PENDING_EXPORTS", "connector": "mvsu.edu"}
    assert detect_scenario(row) == "pending_exports"


def test_detect_deletion_access_violation() -> None:
    row = {
        "category": "ACCOUNT_ERRORS",
        "details": "Deletion access violation — object recovered from the recycle bin",
    }
    assert detect_scenario(row) == "deletion_access_violation"


def test_pending_exports_one_click_plan() -> None:
    row = {"category": "PENDING_EXPORTS", "connector": "mvsu.edu"}
    questions = build_questions("pending_exports", {})
    answers = {"confirm_exports": True}
    assert questions_complete(questions, answers)
    plan = build_plan("pending_exports", {}, answers, row=row)
    assert plan.one_click
    assert plan.steps[0].heal_action == "confirm_pending_exports"


def test_license_retention_plan() -> None:
    row = {"category": "RUN_ERRORS", "connector": "mvsu.edu - AAD"}
    context = {
        "cloud_id": "f64b9d77-0e36-4f28-8509-7c8cb43ecec5",
        "distinguished_name": "CN=Theresa Duval,OU=DISABLED,DC=mvsu,DC=edu",
        "user_principal_name": "theresa.duval@mvsu.edu",
        "on_premises": {"enabled": False, "in_disabled_ou": True},
        "cloud": {"account_enabled": False, "on_premises_sync_enabled": False},
    }
    answers = {
        "should_exist": "yes",
        "onprem_intent": "stay_disabled",
        "mailbox_ok": True,
    }
    plan = build_plan("deletion_access_violation", context, answers, row=row)
    kinds = [step.kind for step in plan.steps]
    assert "warden_cloud_soft_delete" in kinds
    assert "warden_heal" in kinds
    assert "warden_adsync" in kinds


def test_intentional_deletion_plan() -> None:
    row = {"connector": "mvsu.onmicrosoft.com - AAD"}
    context = {"cloud_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
    answers = {"should_exist": "no"}
    plan = build_plan("deletion_access_violation", context, answers, row=row)
    assert plan.one_click
    assert plan.steps[0].kind == "warden_cloud_soft_delete"


def test_run_export_errors_advances_without_recursion() -> None:
    from app.transform.sync_remediation import effective_scenario

    row = {"category": "RUN_ERRORS", "connector": "mvsu.onmicrosoft.com - AAD"}
    context = {
        "cloud_id": "f64b9d77-0e36-4f28-8509-7c8cb43ecec5",
        "user_principal_name": "tduval@mvsu.edu",
        "cloud": {"on_premises_sync_enabled": False, "account_enabled": False},
    }
    triage_answers = {
        "has_object_id": "yes",
        "object_confirmed": True,
    }
    assert effective_scenario("run_export_errors", context, triage_answers, row=row) == (
        "deletion_access_violation"
    )
    questions = build_questions("deletion_access_violation", context)
    assert not questions_complete(questions, triage_answers)
    full_answers = {
        **triage_answers,
        "should_exist": "yes",
        "onprem_intent": "stay_disabled",
        "mailbox_ok": True,
    }
    plan = build_plan(
        effective_scenario("run_export_errors", context, full_answers, row=row),
        context,
        full_answers,
        row=row,
    )
    assert any(step.kind == "warden_cloud_soft_delete" for step in plan.steps)
