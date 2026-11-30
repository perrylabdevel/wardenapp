"""A job outlives the request, the process and the proxy that started it.

A 3,000-row import used to run inside one HTTP request and save nothing until
the end: a reverse-proxy timeout read as a failure while the thread kept
writing to AD, and a restart left accounts in AD with no job at all. Jobs a
dead process left "running" stayed running for ever, and nothing stopped a
restart from killing live work. These tests cover each of those.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.audit.logger import AuditLogger
from tests.test_import_gate import FakeDirectory, row, service


# ---------- the job is on disk before the first write, and kept up to date ----------


class _WatchingDirectory(FakeDirectory):
    """Records, at each create, what the job on disk said at that moment."""

    def __init__(self, audit: AuditLogger, **kwargs) -> None:
        super().__init__(**kwargs)
        self.audit = audit
        self.seen: list[dict] = []

    def create_user(self, **kwargs) -> str:
        ids = self.audit.running_job_ids()
        meta = self.audit.load_job_meta(ids[0]) if ids else None
        self.seen.append((meta or {}).get("summary", {}))
        return super().create_user(**kwargs)


def _rows(count: int):
    return [
        row(
            line_number=index + 2,
            student_id=f"9{index:08d}",
            sam_account_name=f"user{index}",
            mail=f"user{index}@mvsu.edu",
            user_principal_name=f"user{index}@mvsu.edu",
        )
        for index in range(count)
    ]


def test_a_live_run_is_saved_as_running_before_it_writes_and_checkpointed(tmp_path) -> None:
    svc = service(tmp_path, FakeDirectory())
    directory = _WatchingDirectory(svc.audit)
    svc._ad_client = lambda: directory  # type: ignore[method-assign]

    job = svc.execute_import(_rows(25), source_files=["students.csv"], dry_run=False)

    # Before the first create the job already existed, marked running.
    assert directory.seen[0]["PROGRESS_STATUS"] == "running"
    assert directory.seen[0]["PROGRESS_TOTAL"] == 25
    # Later creates saw the checkpointed progress.
    assert max(s.get("PROGRESS_DONE", 0) for s in directory.seen) >= 20
    # Finished: a plain summary, no progress keys left behind.
    assert job.summary == {"CREATED": 25}
    assert svc.audit.running_job_ids() == []


class _DyingDirectory(FakeDirectory):
    def __init__(self, die_after: int) -> None:
        super().__init__()
        self.die_after = die_after

    def create_user(self, **kwargs) -> str:
        if len(self.created) >= self.die_after:
            raise SystemExit("process killed")  # not an Exception: escapes the row handler
        return super().create_user(**kwargs)


def test_a_run_killed_part_way_leaves_its_finished_rows_on_disk(tmp_path) -> None:
    directory = _DyingDirectory(die_after=13)
    svc = service(tmp_path, directory)
    with pytest.raises(SystemExit):
        svc.execute_import(_rows(30), source_files=["students.csv"], dry_run=False)

    # What a crash leaves: the last checkpoint, still marked running.
    [job_id] = svc.audit.running_job_ids()
    job = svc.audit.load_job(job_id)
    assert len(job.rows) == 10  # the checkpoint before the kill
    assert all(r["status"] == "CREATED" for r in job.rows)

    # The next startup closes it out honestly.
    assert svc.audit.mark_interrupted_jobs() == [job_id]
    job = svc.audit.load_job(job_id)
    assert job.summary["PROGRESS_STATUS"] == "interrupted"
    assert job.summary["CREATED"] == 10
    assert job.issues[-1]["code"] == "JOB_INTERRUPTED"
    assert svc.audit.running_job_ids() == []


def test_an_error_outside_the_rows_marks_the_job_failed(tmp_path) -> None:
    class _NoAD(FakeDirectory):
        def __enter__(self):
            raise ConnectionError("no domain controller answered")

    svc = service(tmp_path, _NoAD())
    with pytest.raises(ConnectionError):
        svc.execute_import(_rows(3), source_files=["students.csv"], dry_run=False)
    [meta] = [svc.audit.load_job_meta(item["job_id"]) for item in svc.audit.list_jobs()]
    assert meta["summary"]["PROGRESS_STATUS"] == "failed"
    assert "no domain controller answered" in meta["issues"][-1]["message"]
    assert svc.audit.running_job_ids() == []


# ---------- the job index ----------


def test_concurrent_saves_lose_no_index_entries(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    # An index must already exist: with none, every thread rebuilds it from the
    # job files on disk, and that self-healing path hides the lost update.
    audit.save_job_meta(audit.create_job(dry_run=True, source_files=[], run_type="import"))
    jobs = [audit.create_job(dry_run=True, source_files=[], run_type="import") for _ in range(40)]
    # Each thread's job file is on disk before the race, as in a real save.
    barrier = threading.Barrier(len(jobs))

    def save(job):
        barrier.wait()
        audit.save_job_meta(job)

    threads = [threading.Thread(target=save, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert audit.job_count() == len(jobs) + 1


def test_retention_never_deletes_a_running_job(tmp_path) -> None:
    audit = AuditLogger(tmp_path, retention_max_jobs=1)
    running = audit.create_job(dry_run=False, source_files=[], run_type="import")
    running.created_at = "2000-01-01T00:00:00+00:00"  # oldest, so first in line
    running.summary = {"PROGRESS_STATUS": "running", "PROGRESS_DONE": 0, "PROGRESS_TOTAL": 5}
    audit.save_job_meta(running)
    for _ in range(3):
        audit.save_job(audit.create_job(dry_run=True, source_files=[], run_type="import"))
    assert running.job_id in {item["job_id"] for item in audit.list_jobs(limit=0)}


# ---------- POST /api/import with background: true ----------


@pytest.fixture
def api(tmp_path, monkeypatch):
    from app.api import routes

    directory = FakeDirectory()
    svc = service(tmp_path, directory)
    monkeypatch.setattr(routes, "get_service", lambda: svc)
    monkeypatch.setattr(routes, "_get_audit", lambda: svc.audit)
    test_app = FastAPI()
    test_app.include_router(routes.router)
    return TestClient(test_app), svc, directory


def _wait_until_done(client, job_id, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        meta = client.get(f"/api/jobs/{job_id}", params={"include_rows": "false"}).json()
        if meta["summary"].get("PROGRESS_STATUS") != "running":
            return meta
        time.sleep(0.05)
    raise AssertionError("background import never finished")


def test_a_background_import_answers_at_once_and_finishes_on_its_own(api) -> None:
    client, svc, directory = api
    planned = [r.to_dict() for r in _rows(12)]
    response = client.post(
        "/api/import",
        json={
            "planned_rows": planned,
            "dry_run": False,
            "background": True,
            "assign_license": False,
            "run_adsync": False,
            "post_banner": False,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["background"] is True
    assert body["summary"]["PROGRESS_STATUS"] == "running"

    meta = _wait_until_done(client, body["job_id"])
    assert meta["summary"] == {"CREATED": 12}
    assert len(directory.created) == 12


def test_a_background_import_that_fails_says_so_on_the_job(api, monkeypatch) -> None:
    client, svc, directory = api

    def boom(self, job, **kwargs):
        raise RuntimeError("licensing service exploded")

    monkeypatch.setattr(type(svc), "assign_licenses_for_job", boom)
    response = client.post(
        "/api/import",
        json={"planned_rows": [r.to_dict() for r in _rows(2)], "dry_run": False, "background": True},
    )
    meta = _wait_until_done(client, response.json()["job_id"])
    assert meta["summary"]["PROGRESS_STATUS"] == "failed"
    assert "licensing service exploded" in meta["issues"][-1]["message"]
    # The accounts the run made before the failure are still recorded.
    assert meta["summary"]["CREATED"] == 2


# ---------- restart and update refuse while jobs run ----------


@pytest.fixture
def busy_server(tmp_path, monkeypatch):
    from app.api import routes
    from app.server_supervision import MODE_WINSW, Supervision

    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=False, source_files=[], run_type="import")
    job.summary = {"PROGRESS_STATUS": "running", "PROGRESS_DONE": 40, "PROGRESS_TOTAL": 3000}
    audit.save_job_meta(job)
    monkeypatch.setattr(routes, "_get_audit", lambda: audit)
    supervision = Supervision(mode=MODE_WINSW, service_id="Warden", wrapper_path="C:/Warden/Warden.exe")
    test_app = FastAPI()
    test_app.include_router(routes.router)
    return TestClient(test_app), job, supervision


def test_restart_is_refused_while_a_job_runs(busy_server) -> None:
    client, job, supervision = busy_server
    with (
        patch("app.api.routes.detect_supervision", return_value=supervision),
        patch("app.api.routes.request_supervisor_restart", return_value={}) as ask,
    ):
        refused = client.post("/api/server/restart")
        assert refused.status_code == 409
        assert job.job_id[:8] in refused.json()["detail"]
        assert "40/3000" in refused.json()["detail"]
        ask.assert_not_called()

        forced = client.post("/api/server/restart", params={"force": "true"})
        assert forced.status_code == 200
        ask.assert_called_once()


def test_update_is_refused_while_a_job_runs_before_touching_code(busy_server) -> None:
    client, job, supervision = busy_server
    with (
        patch("app.api.routes.detect_supervision", return_value=supervision),
        patch("app.api.routes.server_update.apply_update") as apply,
    ):
        refused = client.post("/api/server/update")
        assert refused.status_code == 409
        apply.assert_not_called()


# ---------- POST /api/jobs/{id}/assign-licenses with background: true ----------


def _imported_job(svc, count=3):
    return svc.execute_import(_rows(count), source_files=["students.csv"], dry_run=False)


def _wait_for_licensing(client, job_id, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        meta = client.get(f"/api/jobs/{job_id}", params={"include_rows": "false"}).json()
        if (meta.get("licensing") or {}).get("status") != "running":
            return meta
        time.sleep(0.05)
    raise AssertionError("licence pass never finished")


def test_a_background_licence_pass_answers_at_once_and_records_its_result(api, monkeypatch) -> None:
    client, svc, _directory = api
    job = _imported_job(svc)
    gate = threading.Event()

    def assign(self, job, **kwargs):
        gate.wait(5)
        job.summary["LICENSE_ASSIGNED"] = 3
        return {"status": "completed", "summary": {"ASSIGNED": 3}, "message": ""}

    monkeypatch.setattr(type(svc), "assign_licenses_for_job", assign)
    started = client.post(f"/api/jobs/{job.job_id}/assign-licenses", json={"background": True}).json()
    assert started["licensing"]["status"] == "running"
    # Visible to restart / update / the startup sweep while it runs.
    assert svc.audit.running_job_ids() == [job.job_id]

    gate.set()
    meta = _wait_for_licensing(client, job.job_id)
    assert meta["licensing"]["status"] == "completed"
    assert meta["summary"] == {"CREATED": 3, "LICENSE_ASSIGNED": 3}
    # The job file is written before the index entry, so give the index a beat.
    deadline = time.time() + 5
    while svc.audit.running_job_ids() and time.time() < deadline:
        time.sleep(0.02)
    assert svc.audit.running_job_ids() == []


def test_a_second_request_attaches_to_the_running_pass(api, monkeypatch) -> None:
    client, svc, _directory = api
    job = _imported_job(svc)
    gate = threading.Event()
    calls = []

    def assign(self, job, **kwargs):
        calls.append(job.job_id)
        gate.wait(5)
        return {"status": "completed", "summary": {}, "message": ""}

    monkeypatch.setattr(type(svc), "assign_licenses_for_job", assign)
    client.post(f"/api/jobs/{job.job_id}/assign-licenses", json={"background": True})
    again = client.post(f"/api/jobs/{job.job_id}/assign-licenses", json={"background": True}).json()
    assert again["licensing"]["status"] == "running"
    gate.set()
    _wait_for_licensing(client, job.job_id)
    assert calls == [job.job_id], "a retry started a second pass over the same accounts"


def test_a_licence_pass_that_raises_is_recorded_as_failed(api, monkeypatch) -> None:
    client, svc, _directory = api
    job = _imported_job(svc)

    def assign(self, job, **kwargs):
        raise RuntimeError("Graph token request refused")

    monkeypatch.setattr(type(svc), "assign_licenses_for_job", assign)
    client.post(f"/api/jobs/{job.job_id}/assign-licenses", json={"background": True})
    meta = _wait_for_licensing(client, job.job_id)
    assert meta["licensing"]["status"] == "failed"
    assert "Graph token request refused" in meta["licensing"]["message"]
    assert "PROGRESS_STATUS" not in meta["summary"]


def test_a_licence_pass_cut_off_by_a_restart_is_closed_as_such(tmp_path) -> None:
    from app.api.routes import _mark_licensing_running

    svc = service(tmp_path, FakeDirectory())
    job = _imported_job(svc)
    _mark_licensing_running(svc.audit, job)  # then the process dies

    assert svc.audit.mark_interrupted_jobs() == [job.job_id]
    reloaded = svc.audit.load_job(job.job_id)
    # The import itself finished; only the licence pass is reported cut off.
    assert reloaded.summary == {"CREATED": 3}
    assert reloaded.licensing["status"] == "interrupted"
    assert reloaded.issues[-1]["code"] == "LICENSING_INTERRUPTED"
    assert all(row["status"] == "CREATED" for row in reloaded.rows)


def test_restart_names_a_running_licence_pass(tmp_path, monkeypatch) -> None:
    from app.api import routes
    from app.api.routes import _mark_licensing_running
    from app.server_supervision import MODE_WINSW, Supervision

    svc = service(tmp_path, FakeDirectory())
    job = _imported_job(svc)
    _mark_licensing_running(svc.audit, job)
    monkeypatch.setattr(routes, "_get_audit", lambda: svc.audit)
    test_app = FastAPI()
    test_app.include_router(routes.router)
    supervision = Supervision(mode=MODE_WINSW, service_id="Warden", wrapper_path="C:/Warden/Warden.exe")
    with patch("app.api.routes.detect_supervision", return_value=supervision):
        refused = TestClient(test_app).post("/api/server/restart")
    assert refused.status_code == 409
    assert "licensing" in refused.json()["detail"]
