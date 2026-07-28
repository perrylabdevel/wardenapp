"""PR F — operator attribution on every job, and on denied operations."""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.audit.logger import AuditLogger
from app.main import app
from app.security.events import log_security_event
from app.security.identity import (
    Operator,
    attribution_snapshot,
    development_operator,
    reset_correlation_id,
    reset_operator,
    set_correlation_id,
    set_operator,
)
from app.security.permissions import ROLE_ADMIN, ROLE_OPERATOR, ROLE_READER
from tests.conftest_security import configure_auth, disable_auth, sign_in


@pytest.fixture()
def operator_context():
    operator = Operator(
        object_id="oid-1",
        user_principal_name="operator@mvsu.edu",
        display_name="Test Operator",
        roles=(ROLE_OPERATOR,),
        permissions=frozenset({"import.execute"}),
        session_id="session-1",
        source_ip="100.64.1.5",
        device="operator@mvsu.edu",
    )
    op_token = set_operator(operator)
    corr_token = set_correlation_id("correlation-1")
    yield operator
    reset_correlation_id(corr_token)
    reset_operator(op_token)


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


# ---------------------------------------------------------------------------
# attribution on jobs
# ---------------------------------------------------------------------------


def test_jobs_record_the_operator_and_correlation_id(tmp_path, operator_context) -> None:
    logger = AuditLogger(tmp_path)
    job = logger.create_job(dry_run=False, source_files=["roster.csv"], run_type="import")

    assert job.correlation_id == "correlation-1"
    assert job.operator["user_principal_name"] == "operator@mvsu.edu"
    assert job.operator["object_id"] == "oid-1"
    assert job.operator["roles"] == [ROLE_OPERATOR]
    assert job.operator["permissions"] == ["import.execute"]
    assert job.operator["session_id"] == "session-1"
    assert job.operator["source_ip"] == "100.64.1.5"


def test_attribution_survives_a_save_and_load_round_trip(tmp_path, operator_context) -> None:
    logger = AuditLogger(tmp_path)
    job = logger.create_job(dry_run=True, source_files=[], run_type="ad_audit")
    job.rows = [{"status": "OK", "sam_account_name": "a.user"}]
    logger.save_job(job)

    reloaded = logger.load_job(job.job_id)
    assert reloaded is not None
    assert reloaded.operator["user_principal_name"] == "operator@mvsu.edu"
    assert reloaded.correlation_id == "correlation-1"

    meta = logger.load_job_meta(job.job_id)
    assert meta["operator"]["user_principal_name"] == "operator@mvsu.edu"


def test_job_index_carries_the_operator_for_audit_export(tmp_path, operator_context) -> None:
    logger = AuditLogger(tmp_path)
    job = logger.create_job(dry_run=False, source_files=[], run_type="import")
    job.rows = [{"status": "CREATED"}]
    logger.save_job(job)

    csv_text = logger.export_index_csv()
    assert "operator" in csv_text.splitlines()[0]
    assert "operator@mvsu.edu" in csv_text
    assert "correlation-1" in csv_text


def test_jobs_run_without_a_request_have_no_forged_operator(tmp_path) -> None:
    """A CLI-run job is honestly unattributed rather than attributed to nobody."""
    logger = AuditLogger(tmp_path)
    job = logger.create_job(dry_run=True, source_files=[], run_type="import")
    assert job.operator == {}
    assert job.correlation_id == ""


def test_development_operator_is_marked_unauthenticated() -> None:
    operator = development_operator()
    assert operator.authenticated is False
    assert operator.attribution()["user_principal_name"] == "local-development"


def test_attribution_snapshot_includes_the_correlation_id(operator_context) -> None:
    snapshot = attribution_snapshot()
    assert snapshot["correlation_id"] == "correlation-1"
    assert snapshot["operator"]["display_name"] == "Test Operator"


# ---------------------------------------------------------------------------
# attribution on denied and failed operations
# ---------------------------------------------------------------------------


def test_denied_operations_are_logged_with_attribution(client: TestClient, caplog) -> None:
    csrf = sign_in(client, ROLE_READER)
    with caplog.at_level(logging.WARNING, logger="warden.security"):
        response = client.delete(
            "/api/jobs/some-job",
            headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "DELETE"},
        )
    assert response.status_code == 403

    records = [json.loads(r.message.split("security_event ", 1)[1]) for r in caplog.records if "security_event" in r.message]
    denied = [record for record in records if record["event"] == "authz.denied"]
    assert denied, records
    assert denied[0]["operator"] == "operator@mvsu.edu"
    assert denied[0]["required_permission"] == "job.delete"
    assert denied[0]["outcome"] == "denied"
    assert denied[0]["correlation_id"]


def test_unauthenticated_denials_are_logged(client: TestClient, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="warden.security"):
        assert client.get("/api/jobs").status_code == 401
    events = [json.loads(r.message.split("security_event ", 1)[1]) for r in caplog.records if "security_event" in r.message]
    assert any(event["event"] == "auth.required" for event in events)


def test_failed_operations_are_logged_with_attribution(client: TestClient, caplog) -> None:
    csrf = sign_in(client, ROLE_ADMIN)
    with caplog.at_level(logging.WARNING, logger="warden.security"):
        response = client.delete(
            "/api/jobs/does-not-exist",
            headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "DELETE"},
        )
    assert response.status_code == 404
    events = [json.loads(r.message.split("security_event ", 1)[1]) for r in caplog.records if "security_event" in r.message]
    completed = [event for event in events if event["event"] == "request.completed"]
    assert completed and completed[-1]["outcome"] == "failed"
    assert completed[-1]["operator"] == "operator@mvsu.edu"
    assert completed[-1]["status_code"] == 404


def test_responses_carry_a_correlation_id(client: TestClient) -> None:
    sign_in(client, ROLE_ADMIN)
    first = client.get("/api/jobs").headers["x-correlation-id"]
    second = client.get("/api/jobs").headers["x-correlation-id"]
    assert first and second and first != second


def test_security_event_records_the_expected_fields(operator_context) -> None:
    record = log_security_event(
        "authz.denied",
        operator=operator_context,
        method="POST",
        path="/api/import",
        outcome="denied",
        detail="missing permission import.execute",
    )
    assert record["operator"] == "operator@mvsu.edu"
    assert record["operator_object_id"] == "oid-1"
    assert record["source_ip"] == "100.64.1.5"
    assert record["device"] == "operator@mvsu.edu"
    assert record["correlation_id"] == "correlation-1"
    assert record["timestamp"].endswith("+00:00")
