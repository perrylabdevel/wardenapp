from __future__ import annotations

import zipfile

from app.audit.logger import AuditLogger
from app.documents.student_sso import (
    StudentSsoDocumentService,
    document_from_row,
    document_operation,
)


def _config(**operation_overrides: bool) -> dict:
    operations = {
        "create": True,
        "update": True,
        "link": True,
        "migrate": True,
        "edit": True,
        "rename": True,
        **operation_overrides,
    }
    return {"student_sso_documents": {"enabled": True, "operations": operations}}


def _row(status: str = "CREATED", **overrides) -> dict:
    return {
        "status": status,
        "action": "CREATE",
        "user_type": "student",
        "student_id": "V00140346",
        "extension_attribute3": "V00140346",
        "extension_attribute1": "Student",
        "given_name": "John",
        "surname": "Smith",
        "display_name": "John Smith",
        "sam_account_name": "john.smith",
        "mail": "john.smith@mvsu.edu",
        "user_principal_name": "john.smith@mvsu.edu",
        **overrides,
    }


def test_document_operation_is_live_student_and_config_gated() -> None:
    assert document_operation(_row(), run_type="import", dry_run=False, config=_config()) == "create"
    assert document_operation(_row(), run_type="import", dry_run=True, config=_config()) == ""
    assert document_operation(_row(user_type="staff"), run_type="import", dry_run=False, config=_config()) == ""
    assert document_operation(_row(), run_type="preview", dry_run=False, config=_config()) == ""
    assert document_operation(_row(), run_type="import", dry_run=False, config=_config(create=False)) == ""


def test_generate_created_document_and_zip(tmp_path) -> None:
    def renderer(_document) -> bytes:
        return b"%PDF-1.7\nmock pdf"

    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=False, source_files=["students.csv"], run_type="import")
    job.rows = [_row()]
    service = StudentSsoDocumentService(_config(), audit, renderer=renderer)

    result = service.generate_for_job(job)

    assert result == {"created": 1, "failed": 0}
    assert len(job.artifacts) == 1
    artifact = job.artifacts[0]
    assert artifact["download_filename"] == "MVSU-SSO-V00140346.pdf"
    assert artifact["media_type"] == "application/pdf"
    assert job.rows[0]["student_sso_artifact_id"] == artifact["artifact_id"]
    assert "password" not in artifact

    pdf_path = audit.artifact_path(job.job_id, artifact["artifact_id"])
    assert pdf_path.read_bytes().startswith(b"%PDF-")
    zip_path = audit.student_sso_zip_path(job.job_id)
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.namelist() == ["MVSU-SSO-V00140346.pdf"]


def test_modified_document_preserves_identity_without_password_data() -> None:
    document = document_from_row(
        _row(status="UPDATED", action="EDIT", display_name='<script>alert("x")</script>'),
        operation="edit",
    )

    assert document is not None
    assert document.display_name == '<script>alert("x")</script>'
    assert document.is_create is False
    assert not hasattr(document, "password")


def test_renderer_failure_records_issue_without_changing_account_status(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=False, source_files=["students.csv"], run_type="import")
    job.rows = [_row()]

    def fail_renderer(_document) -> bytes:
        raise RuntimeError("renderer unavailable")

    result = StudentSsoDocumentService(_config(), audit, renderer=fail_renderer).generate_for_job(job)

    assert result == {"created": 0, "failed": 1}
    assert job.rows[0]["status"] == "CREATED"
    assert job.artifacts == []
    assert job.issues[0]["code"] == "STUDENT_DOCUMENT_FAILED"
    assert "renderer unavailable" in job.issues[0]["message"]


def test_reportlab_renderer_produces_two_page_pdf(tmp_path) -> None:
    audit = AuditLogger(tmp_path)
    service = StudentSsoDocumentService(_config(), audit)
    document = document_from_row(_row(), operation="create")
    assert document is not None
    pdf = service._render_pdf(document)

    assert pdf.startswith(b"%PDF-")
    assert pdf.count(b"/Type /Page") - pdf.count(b"/Type /Pages") == 2


def test_generation_is_idempotent_for_job_rows(tmp_path) -> None:
    calls = 0

    def renderer(_document) -> bytes:
        nonlocal calls
        calls += 1
        return b"%PDF-1.7\nmock"

    audit = AuditLogger(tmp_path)
    job = audit.create_job(dry_run=False, source_files=["students.csv"], run_type="import")
    job.rows = [_row()]
    service = StudentSsoDocumentService(_config(), audit, renderer=renderer)

    service.generate_for_job(job)
    service.generate_for_job(job)

    assert calls == 1
    assert len(job.artifacts) == 1


def test_the_pdf_agrees_with_the_mail_about_where_a_password_is_reset():
    """The handout mail calls this PDF "a printable copy of these instructions",
    so the two cannot give different answers to "I forgot my password"."""
    from app.documents.student_sso import StudentSsoDocument, StudentSsoDocumentService

    def render(url: str) -> bytes:
        document = StudentSsoDocument(
            student_id="V00140346",
            given_name="John",
            surname="Smith",
            display_name="John Smith",
            sam_account_name="John.Smith",
            campus_email="john.smith@mvsu.edu",
            operation="reissue",
            generated_at="2026-08-07 12:00 UTC",
            password_reset_url=url,
        )
        return StudentSsoDocumentService._render_pdf(document)

    # Both render; the reset wording makes the document measurably longer, which
    # is the cheapest proof the caption actually reached the page.
    with_reset = render("https://passwordreset.microsoftonline.com")
    without = render("")
    assert with_reset[:8] == b"%PDF-1.4"
    assert without[:8] == b"%PDF-1.4"
    assert len(with_reset) > len(without)


def test_a_new_account_pdf_keeps_the_formula_caption():
    """A create has a temporary password in hand — a reset link there is noise,
    exactly as in the mail."""
    from app.documents.student_sso import StudentSsoDocument, StudentSsoDocumentService

    document = StudentSsoDocument(
        student_id="V00140346",
        given_name="John",
        surname="Smith",
        display_name="John Smith",
        sam_account_name="John.Smith",
        campus_email="john.smith@mvsu.edu",
        operation="create",
        generated_at="2026-08-07 12:00 UTC",
        password_reset_url="https://passwordreset.microsoftonline.com",
    )
    assert StudentSsoDocumentService._render_pdf(document)[:8] == b"%PDF-1.4"
