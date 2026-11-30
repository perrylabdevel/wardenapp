from __future__ import annotations

import copy
import io
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.import_service import (
    ImportService,
    MixedBatchError,
    resolve_row_user_type,
)
from app.transform.source_parser import SourceRow, summarize_batch_formats

_CONFIG: dict[str, Any] = {
    "domains": {"student": "mvsu.edu", "staff": "staff.mvsu.edu"},
    "ous": {
        "student": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        "staff": "OU=process,OU=MVSU Employees,DC=mvsu,DC=edu",
    },
    "defaults": {
        "usage_location": "US",
        "extension_attribute1": {"student": "Student", "staff": "Staff"},
    },
    "sam_account": {"max_length": 20, "suffix_reserve": 3},
    "import": {
        "ms_np_allow_dialin": True,
        "allow_mixed_batch": False,
        "default_batch_mode": "strict",
    },
}


class _FakeClient:
    """No-match AD client — every row plans as a clean CREATE."""

    deprioritize_ous: list[str] = []

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def find_users_by_student_id(self, student_id: str) -> list[Any]:
        return []

    def find_user_by_student_id(self, student_id: str) -> None:
        return None

    def find_users_by_mail(self, mail: str) -> list[Any]:
        return []

    def find_address_holders(self, address):
        return [u.dn for u in self.find_users_by_mail(address)]

    def find_user_by_mail(self, mail: str) -> None:
        return None

    def find_user_by_sam(self, sam: str) -> None:
        return None


def _service(config: dict[str, Any]) -> ImportService:
    svc = ImportService.__new__(ImportService)
    svc.config = config
    svc.reload_config = lambda: None  # type: ignore[method-assign]
    svc._ad_client = lambda: _FakeClient()  # type: ignore[method-assign]
    return svc


def _config(**import_overrides: Any) -> dict[str, Any]:
    config = copy.deepcopy(_CONFIG)
    config["import"].update(import_overrides)
    return config


def _row(student_id: str, csv_format: str, source_file: str) -> SourceRow:
    return SourceRow(
        source_file=source_file,
        line_number=2,
        term="",
        student_id=student_id,
        fname="Jane" if csv_format == "student" else "John",
        lname="Doe" if csv_format == "student" else "Smith",
        ucid=f"UC{student_id}",
        csv_format=csv_format,
    )


# --- parser helper ---------------------------------------------------------


def test_summarize_batch_formats_maps_format_to_files() -> None:
    rows = [
        _row("1", "student", "students_a.csv"),
        _row("2", "student", "students_a.csv"),
        _row("3", "staff", "staff.csv"),
        _row("4", "student", "students_b.csv"),
    ]
    assert summarize_batch_formats(rows) == {
        "student": ["students_a.csv", "students_b.csv"],
        "staff": ["staff.csv"],
    }


def test_summarize_batch_formats_empty() -> None:
    assert summarize_batch_formats([]) == {}


# --- row user type resolution ----------------------------------------------


def test_resolve_row_user_type() -> None:
    staff_row = _row("1", "staff", "staff.csv")
    assert resolve_row_user_type(staff_row, batch_mode="mixed", default_user_type="student") == "staff"
    assert resolve_row_user_type(staff_row, batch_mode="strict", default_user_type="student") == "student"


# --- batch mode resolution --------------------------------------------------


def test_resolve_batch_mode_defaults_to_strict() -> None:
    assert _service(_config()).resolve_batch_mode() == "strict"
    assert _service(_config()).resolve_batch_mode("strict") == "strict"


def test_resolve_batch_mode_explicit_mixed_requires_flag() -> None:
    with pytest.raises(ValueError, match="allow_mixed_batch"):
        _service(_config()).resolve_batch_mode("mixed")


def test_resolve_batch_mode_mixed_when_allowed() -> None:
    svc = _service(_config(allow_mixed_batch=True))
    assert svc.resolve_batch_mode("mixed") == "mixed"


def test_resolve_batch_mode_config_default_mixed_without_flag_falls_back() -> None:
    svc = _service(_config(default_batch_mode="mixed"))
    assert svc.resolve_batch_mode() == "strict"


def test_resolve_batch_mode_config_default_mixed_with_flag() -> None:
    svc = _service(_config(allow_mixed_batch=True, default_batch_mode="mixed"))
    assert svc.resolve_batch_mode() == "mixed"


def test_resolve_batch_mode_rejects_unknown_value() -> None:
    with pytest.raises(ValueError, match="strict"):
        _service(_config()).resolve_batch_mode("both")


# --- strict mode ------------------------------------------------------------


def test_strict_mode_rejects_mixed_formats_with_per_file_breakdown() -> None:
    svc = _service(_config())
    rows = [_row("1", "student", "students.csv"), _row("2", "staff", "staff.csv")]
    with pytest.raises(MixedBatchError) as excinfo:
        svc.preview_rows(rows, user_type="student")
    assert excinfo.value.formats == {"student": ["students.csv"], "staff": ["staff.csv"]}
    assert "students.csv" in str(excinfo.value)
    assert "staff.csv" in str(excinfo.value)


def test_strict_mode_single_format_unchanged() -> None:
    svc = _service(_config())
    planned, issues = svc.preview_rows(
        [_row("1", "student", "students.csv")], user_type="student"
    )
    assert issues == []
    assert planned[0]["user_type"] == "student"
    assert planned[0]["target_ou"] == _CONFIG["ous"]["student"]


# --- mixed mode -------------------------------------------------------------


def test_mixed_mode_routes_rows_by_file_format() -> None:
    svc = _service(_config(allow_mixed_batch=True))
    rows = [_row("1", "student", "students.csv"), _row("2", "staff", "staff.csv")]
    planned, issues = svc.preview_rows(rows, user_type="student", batch_mode="mixed")
    assert issues == []
    by_id = {row["student_id"]: row for row in planned}

    student = by_id["1"]
    assert student["user_type"] == "student"
    assert student["target_ou"] == _CONFIG["ous"]["student"]
    assert student["extension_attribute1"] == "Student"
    assert student["mail"].endswith("@mvsu.edu")

    staff = by_id["2"]
    assert staff["user_type"] == "staff"
    assert staff["target_ou"] == _CONFIG["ous"]["staff"]
    assert staff["extension_attribute1"] == ""
    assert staff["extension_attribute2"] == "Staff"
    assert staff["mail"].endswith("@staff.mvsu.edu")


def test_mixed_mode_rejects_target_ou_override_for_mixed_formats() -> None:
    svc = _service(_config(allow_mixed_batch=True))
    rows = [_row("1", "student", "students.csv"), _row("2", "staff", "staff.csv")]
    with pytest.raises(ValueError, match="target OU override"):
        svc.preview_rows(
            rows,
            user_type="student",
            batch_mode="mixed",
            target_ou_override="OU=custom,DC=mvsu,DC=edu",
        )


# --- batch summary -----------------------------------------------------------


def test_build_batch_summary() -> None:
    rows = [
        _row("1", "student", "students.csv"),
        _row("2", "student", "students.csv"),
        _row("3", "staff", "staff.csv"),
    ]
    summary = ImportService.build_batch_summary(rows, batch_mode="mixed")
    assert summary == {
        "batch_mode": "mixed",
        "student_files": 1,
        "staff_files": 1,
        "student_rows": 2,
        "staff_rows": 1,
        "mixed_batch": True,
        "files": {"student": ["students.csv"], "staff": ["staff.csv"]},
    }


def test_build_batch_summary_single_format() -> None:
    summary = ImportService.build_batch_summary(
        [_row("1", "student", "students.csv")], batch_mode="strict"
    )
    assert summary["mixed_batch"] is False
    assert summary["staff_files"] == 0
    assert summary["staff_rows"] == 0


# --- API ---------------------------------------------------------------------

_STUDENT_CSV = b"ID,FNAME,LNAME,UCID,TERM,SCHOOL\n201,Jane,Doe,UC1,,\n"
_STAFF_CSV = b"ID,FIRST_NAME,LAST_NAME,UCID,EMAIL_ADDRESS\n301,John,Smith,UC2,\n"


class _FakeJob:
    job_id = "job-1"
    created_at = "2026-07-19T00:00:00Z"
    run_type = "preview"
    dry_run = False
    source_files: list[str] = []
    target_ou = ""
    summary: dict[str, int] = {}
    issues: list[dict[str, Any]] = []
    adsync = None
    licensing = None
    rows: list[dict[str, Any]] = []

    def report_paths(self) -> dict[str, str]:
        return {}


class _StubPreviewService:
    def __init__(self, *, allow_mixed: bool) -> None:
        self.config = _config(allow_mixed_batch=allow_mixed)

    def resolve_batch_mode(self, requested: str | None = None) -> str:
        return ImportService.resolve_batch_mode(self, requested)

    build_batch_summary = staticmethod(ImportService.build_batch_summary)

    def preview_rows(self, rows: list[SourceRow], **kwargs: Any) -> tuple[list, list]:
        mode = self.resolve_batch_mode(kwargs.get("batch_mode"))
        formats = summarize_batch_formats(rows)
        if mode != "mixed" and len(formats) > 1:
            raise MixedBatchError(formats)
        return (
            [{"student_id": row.student_id, "user_type": row.csv_format} for row in rows],
            [],
        )

    def resolve_target_ou(self, user_type: str, override: str | None = None) -> str:
        return self.config["ous"][user_type]

    def save_preview_report(self, **kwargs: Any) -> _FakeJob:
        job = _FakeJob()
        job.source_files = kwargs.get("source_files", [])
        job.target_ou = kwargs.get("target_ou", "")
        job.rows = kwargs.get("planned_rows", [])
        job.issues = kwargs.get("issues", [])
        return job


@pytest.fixture
def api_client() -> TestClient:
    from app.api import routes

    test_app = FastAPI()
    test_app.include_router(routes.router)
    return TestClient(test_app)


def _upload_files() -> list[tuple[str, tuple[str, io.BytesIO, str]]]:
    return [
        ("files", ("students.csv", io.BytesIO(_STUDENT_CSV), "text/csv")),
        ("files", ("staff.csv", io.BytesIO(_STAFF_CSV), "text/csv")),
    ]


def test_preview_api_mixed_batch_returns_batch_summary(monkeypatch, api_client) -> None:
    from app.api import routes

    monkeypatch.setattr(routes, "get_service", lambda: _StubPreviewService(allow_mixed=True))
    response = api_client.post(
        "/api/preview?user_type=student&batch_mode=mixed", files=_upload_files()
    )
    assert response.status_code == 200
    data = response.json()
    summary = data["batch_summary"]
    assert summary["mixed_batch"] is True
    assert summary["batch_mode"] == "mixed"
    assert summary["student_files"] == 1
    assert summary["staff_files"] == 1
    assert data["target_ou"] == "mixed"
    types = {row["user_type"] for row in data["planned_rows"]}
    assert types == {"student", "staff"}


def test_preview_api_strict_rejects_mixed_with_structured_400(monkeypatch, api_client) -> None:
    from app.api import routes

    monkeypatch.setattr(routes, "get_service", lambda: _StubPreviewService(allow_mixed=False))
    response = api_client.post("/api/preview?user_type=student", files=_upload_files())
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["error"] == "MIXED_BATCH"
    assert detail["files"] == {"student": ["students.csv"], "staff": ["staff.csv"]}
    assert "mixed" in detail["message"].lower()


def test_preview_api_explicit_mixed_rejected_when_disabled(monkeypatch, api_client) -> None:
    from app.api import routes

    monkeypatch.setattr(routes, "get_service", lambda: _StubPreviewService(allow_mixed=False))
    response = api_client.post(
        "/api/preview?user_type=student&batch_mode=mixed", files=_upload_files()
    )
    assert response.status_code == 400
    assert "allow_mixed_batch" in str(response.json()["detail"])


def test_upload_api_reports_batch_formats(api_client) -> None:
    response = api_client.post("/api/upload?user_type=student", files=_upload_files())
    assert response.status_code == 200
    data = response.json()
    assert data["mixed_batch"] is True
    assert data["batch_formats"] == {"student": ["students.csv"], "staff": ["staff.csv"]}


def test_compare_api_rejects_mixed_formats(api_client) -> None:
    response = api_client.post("/api/ad/compare?user_type=student", files=_upload_files())
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["error"] == "MIXED_BATCH"
    assert detail["files"] == {"student": ["students.csv"], "staff": ["staff.csv"]}
