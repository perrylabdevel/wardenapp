"""A job id from a URL is never a path.

`/api/jobs/{job_id}` and its sub-routes build file names from the id. Starlette
decodes %5C to a backslash and the route segment matches anything but "/", so
on the Windows server `..\\..\\x` or `C:\\...\\x` reached outside data/audit and
read any JSON file at Reader tier; `pilot-identity-reservations` read a non-job
file from the audit folder itself. Every id Warden issues is a uuid4, so the
store now accepts exactly that, and a loaded file must name itself.
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.audit.logger import AuditLogger, InvalidJobId, is_job_id

HOSTILE_IDS = [
    "..\\..\\secrets",
    "..\\..\\..\\Windows\\win.ini",
    "C:\\Warden\\config",
    "../../etc/passwd",
    "pilot-identity-reservations",
    "_index",
    "",
    "00000000-0000-4000-8000-00000000BEEF",  # issued ids are lowercase
    "00000000-0000-4000-8000-00000000beef.json",
]


@pytest.mark.parametrize("job_id", HOSTILE_IDS)
def test_nothing_but_an_issued_job_id_is_read(tmp_path, job_id) -> None:
    audit = AuditLogger(tmp_path)
    (tmp_path / "pilot-identity-reservations.json").write_text(json.dumps({"job_id": "pilot-identity-reservations"}))
    assert audit.load_job(job_id) is None
    assert audit.load_job_meta(job_id) is None
    assert audit.report_file_path(job_id, "results_csv") is None
    assert audit.delete_job(job_id) is False
    with pytest.raises(InvalidJobId):
        audit.artifact_dir(job_id)


def test_a_file_that_is_not_the_job_it_is_named_for_is_not_read(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    real = audit.create_job(dry_run=True, source_files=[], run_type="import")
    audit.save_job(real)
    impostor = "11111111-1111-4111-8111-111111111111"
    (tmp_path / f"{impostor}.json").write_text((tmp_path / f"{real.job_id}.json").read_text())
    assert audit.load_job_meta(impostor) is None
    assert audit.load_job(real.job_id) is not None


def test_issued_ids_are_accepted(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=True, source_files=[], run_type="import")
    assert is_job_id(job.job_id)
    audit.save_job(job)
    assert audit.load_job(job.job_id).job_id == job.job_id


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.api import routes

    audit = AuditLogger(tmp_path)
    monkeypatch.setattr(routes, "_get_audit", lambda: audit)
    test_app = FastAPI()
    test_app.include_router(routes.router)
    return TestClient(test_app)


@pytest.mark.parametrize(
    "path",
    [
        "/api/jobs/..%5C..%5Csecrets",
        "/api/jobs/C:%5CWarden%5Cconfig",
        "/api/jobs/pilot-identity-reservations",
        "/api/jobs/..%5C..%5Csecrets/rows",
        "/api/jobs/..%5C..%5Csecrets/report/results",
        "/api/jobs/..%5C..%5Csecrets/artifacts/x",
    ],
)
def test_hostile_ids_are_not_found_over_http(client, path) -> None:
    assert client.get(path).status_code == 404


# ---------- the SSO packet zip needs artifact.download ----------


@pytest.fixture
def signed_in_app(tmp_path, monkeypatch):
    from app.api import routes
    from app.main import app
    from tests.conftest_security import configure_auth, disable_auth

    audit = AuditLogger(tmp_path)
    monkeypatch.setattr(routes, "_get_audit", lambda: audit)
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client, audit
    disable_auth()


def _job_with_zip(audit: AuditLogger) -> str:
    job = audit.create_job(dry_run=False, source_files=[], run_type="import")
    audit.save_job(job)
    audit.student_sso_zip_path(job.job_id).write_bytes(b"PK\x03\x04 packets")
    return job.job_id


def test_a_reader_cannot_download_every_sso_packet_through_the_report_route(signed_in_app) -> None:
    from tests.conftest_security import sign_in

    client, audit = signed_in_app
    job_id = _job_with_zip(audit)
    sign_in(client, "Warden.Reader")
    response = client.get(f"/api/jobs/{job_id}/report/student_sso_zip")
    assert response.status_code == 403
    # The CSV reports stay readable at the same tier.
    assert client.get(f"/api/jobs/{job_id}/report/summary").status_code in {200, 404}


def test_an_admin_can_download_the_sso_packets(signed_in_app) -> None:
    from tests.conftest_security import sign_in

    client, audit = signed_in_app
    job_id = _job_with_zip(audit)
    sign_in(client, "Warden.Admin")
    response = client.get(f"/api/jobs/{job_id}/report/student_sso_zip")
    assert response.status_code == 200
    assert response.content.startswith(b"PK")
