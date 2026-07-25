from __future__ import annotations

import os
import re
import uuid
from io import BytesIO
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.audit.logger import AuditLogger, ImportJob
from app.audit.student_identity import campus_email, first_value, is_student_identity, student_number

_STATUS_OPERATIONS = {
    "CREATED": "create",
    "UPDATED": "update",
    "LINKED": "link",
    "MIGRATED": "migrate",
    "RENAMED": "rename",
}


@dataclass(frozen=True)
class StudentSsoDocument:
    student_id: str
    given_name: str
    surname: str
    display_name: str
    sam_account_name: str
    campus_email: str
    operation: str
    generated_at: str

    @property
    def is_create(self) -> bool:
        return self.operation == "create"


def _operation_for_row(row: dict[str, Any], *, run_type: str) -> str:
    status = str(row.get("status") or "").upper()
    if run_type == "user_edit" and status == "UPDATED":
        return "edit"
    if run_type == "user_rename" and status == "RENAMED":
        return "rename"
    if run_type == "user_pilot_migration" and status == "MIGRATED":
        return "migrate"
    return _STATUS_OPERATIONS.get(status, "")


def document_operation(
    row: dict[str, Any],
    *,
    run_type: str,
    dry_run: bool,
    config: dict[str, Any],
) -> str:
    """Return the enabled live operation for an eligible student row."""
    if dry_run or run_type == "preview" or not is_student_identity(
        row, student_only_run=run_type == "user_pilot_migration"
    ):
        return ""
    cfg = config.get("student_sso_documents", {}) or {}
    if not cfg.get("enabled", False):
        return ""
    operation = _operation_for_row(row, run_type=run_type)
    operations = cfg.get("operations", {}) or {}
    return operation if operation and operations.get(operation, True) else ""


def document_from_row(row: dict[str, Any], *, operation: str) -> StudentSsoDocument | None:
    student_id = student_number(row)
    email = campus_email(row)
    sam = first_value(row, ("sam_account_name",))
    display = first_value(row, ("display_name",))
    given = first_value(row, ("given_name",))
    surname = first_value(row, ("surname",))
    if not display:
        display = " ".join(part for part in (given, surname) if part)
    if not student_id or not email or not sam or not display:
        return None
    return StudentSsoDocument(
        student_id=student_id,
        given_name=given,
        surname=surname,
        display_name=display,
        sam_account_name=sam,
        campus_email=email,
        operation=operation,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    )


def _safe_download_filename(student_id: str) -> str:
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "-", student_id).strip("-") or "student"
    return f"MVSU-SSO-{safe_id}.pdf"


class StudentSsoDocumentService:
    def __init__(
        self,
        config: dict[str, Any],
        audit: AuditLogger,
        *,
        renderer: Callable[[StudentSsoDocument], bytes] | None = None,
    ) -> None:
        self.config = config
        self.audit = audit
        self.renderer = renderer

    @staticmethod
    def _render_pdf(document: StudentSsoDocument) -> bytes:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import letter
            from reportlab.lib.units import inch
            from reportlab.pdfbase.pdfmetrics import stringWidth
            from reportlab.pdfgen import canvas
        except ImportError as exc:
            raise RuntimeError(
                "ReportLab is not installed; install project requirements to generate student SSO PDFs"
            ) from exc

        buffer = BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=letter, pageCompression=1)
        width, height = letter
        green = colors.HexColor("#1f6b3b")
        gold = colors.HexColor("#d5aa2d")
        navy = colors.HexColor("#172033")
        gray = colors.HexColor("#657087")
        pale_green = colors.HexColor("#eef6f0")
        pale_gold = colors.HexColor("#fff8df")
        pale_gray = colors.HexColor("#f7f9fc")

        def wrapped(text: str, x: float, y: float, max_width: float, *, font: str = "Helvetica", size: float = 10.5, leading: float = 14) -> float:
            words = str(text).split()
            lines: list[str] = []
            line = ""
            for word in words:
                candidate = f"{line} {word}".strip()
                if line and stringWidth(candidate, font, size) > max_width:
                    lines.append(line)
                    line = word
                else:
                    line = candidate
            if line:
                lines.append(line)
            pdf.setFont(font, size)
            pdf.setFillColor(navy)
            for value in lines:
                pdf.drawString(x, y, value)
                y -= leading
            return y

        def brand() -> None:
            pdf.setFillColor(green)
            pdf.circle(0.82 * inch, height - 0.76 * inch, 0.34 * inch, fill=1, stroke=0)
            pdf.setFillColor(colors.white)
            pdf.setFont("Helvetica-Bold", 13)
            pdf.drawCentredString(0.82 * inch, height - 0.81 * inch, "MVSU")
            pdf.setFillColor(green)
            pdf.setFont("Helvetica-Bold", 14)
            pdf.drawString(1.3 * inch, height - 0.65 * inch, "MISSISSIPPI VALLEY STATE UNIVERSITY")
            pdf.setFillColor(gray)
            pdf.setFont("Helvetica-Bold", 8)
            pdf.drawString(1.3 * inch, height - 0.85 * inch, "OFFICE OF INFORMATION TECHNOLOGY")
            pdf.setStrokeColor(green)
            pdf.setLineWidth(3)
            pdf.line(0.55 * inch, height - 1.18 * inch, width - 0.55 * inch, height - 1.18 * inch)

        def footer(left: str, right: str = "SSO-01") -> None:
            pdf.setStrokeColor(colors.HexColor("#d8deea"))
            pdf.setLineWidth(0.5)
            pdf.line(0.68 * inch, 0.52 * inch, width - 0.68 * inch, 0.52 * inch)
            pdf.setFillColor(gray)
            pdf.setFont("Helvetica", 7.5)
            pdf.drawString(0.68 * inch, 0.35 * inch, left)
            pdf.drawRightString(width - 0.68 * inch, 0.35 * inch, right)

        def section_number(number: str, title: str, y: float) -> float:
            pdf.setFillColor(green)
            pdf.circle(0.82 * inch, y + 3, 0.16 * inch, fill=1, stroke=0)
            pdf.setFillColor(colors.white)
            pdf.setFont("Helvetica-Bold", 8)
            pdf.drawCentredString(0.82 * inch, y, number)
            pdf.setFillColor(green)
            pdf.setFont("Helvetica-Bold", 15)
            pdf.drawString(1.08 * inch, y - 2, title)
            return y - 0.3 * inch

        brand()
        pdf.setFillColor(green)
        pdf.setFont("Helvetica-Bold", 28)
        pdf.drawString(0.68 * inch, height - 1.7 * inch, "MVSU SSO Account")
        pdf.drawString(0.68 * inch, height - 2.08 * inch, "Login Instructions")
        y = wrapped(
            "Your MVSU single sign-on account provides access to university email, campus Wi-Fi, university computers, and other online resources.",
            0.68 * inch,
            height - 2.42 * inch,
            width - 1.36 * inch,
            size=10,
            leading=13,
        )

        card_top = y - 10
        card_height = 1.22 * inch
        pdf.setFillColor(pale_gray)
        pdf.roundRect(0.68 * inch, card_top - card_height, width - 1.36 * inch, card_height, 7, fill=1, stroke=0)
        pdf.setFillColor(gold)
        pdf.rect(0.68 * inch, card_top - card_height, 5, card_height, fill=1, stroke=0)
        fields = (
            ("STUDENT", document.display_name, 0.88, card_top - 0.25 * inch),
            ("UNIVERSITY ID", document.student_id, 0.88, card_top - 0.72 * inch),
            ("USERNAME", document.sam_account_name, 3.95, card_top - 0.72 * inch),
            ("CAMPUS EMAIL", document.campus_email, 0.88, card_top - 1.05 * inch),
        )
        for label, value, x_in, value_y in fields:
            pdf.setFillColor(gray)
            pdf.setFont("Helvetica-Bold", 7)
            pdf.drawString(x_in * inch, value_y + 11, label)
            pdf.setFillColor(navy)
            pdf.setFont("Helvetica-Bold", 10.5)
            pdf.drawString(x_in * inch, value_y, value)

        y = section_number("01", "Accessing Your MVSU Email", card_top - card_height - 0.4 * inch)
        y = wrapped("1. Go to outlook.office.com.", 0.9 * inch, y, width - 1.7 * inch)
        pdf.linkURL("https://outlook.office.com/", (1.48 * inch, y + 12, 2.65 * inch, y + 25), relative=0)
        y = wrapped(f"2. Sign in with your full campus email address: {document.campus_email}", 0.9 * inch, y - 2, width - 1.7 * inch)
        y = wrapped(f"3. For campus systems, use the username: {document.sam_account_name}", 0.9 * inch, y - 2, width - 1.7 * inch)

        box_top = y - 8
        box_height = 0.78 * inch if document.is_create else 0.7 * inch
        pdf.setFillColor(pale_gold)
        pdf.roundRect(0.82 * inch, box_top - box_height, width - 1.64 * inch, box_height, 6, fill=1, stroke=0)
        pdf.setFillColor(gold)
        pdf.rect(0.82 * inch, box_top - box_height, 4, box_height, fill=1, stroke=0)
        if document.is_create:
            pdf.setFillColor(navy)
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(1.02 * inch, box_top - 0.22 * inch, "Initial temporary-password formula")
            wrapped("University ID + @ + first initial + last initial. Example format: V00140346@JS. The actual password is not printed on this document.", 1.02 * inch, box_top - 0.43 * inch, width - 2.05 * inch, size=9, leading=11)
        else:
            pdf.setFillColor(navy)
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(1.02 * inch, box_top - 0.22 * inch, "Your existing password has not changed.")
            wrapped("Continue using your current password. The initial temporary-password formula does not reset or replace an existing password.", 1.02 * inch, box_top - 0.43 * inch, width - 2.05 * inch, size=9, leading=11)

        y = section_number("02", "Campus Wi-Fi & University Computers", box_top - box_height - 0.38 * inch)
        wrapped(f"When a campus computer or Wi-Fi prompt asks for a username, use {document.sam_account_name} rather than the full email address unless the sign-in screen specifically requests an email.", 0.9 * inch, y, width - 1.7 * inch, size=10)
        footer("Mississippi Valley State University - Office of Information Technology")
        pdf.showPage()

        brand()
        y = section_number("03", "Need Help?", height - 1.72 * inch)
        y = wrapped("If you cannot sign in or need help with your MVSU account, contact the IT Help Desk.", 0.9 * inch, y, width - 1.7 * inch)
        pdf.setFillColor(pale_gray)
        pdf.roundRect(0.82 * inch, y - 0.78 * inch, 3.15 * inch, 0.62 * inch, 6, fill=1, stroke=0)
        pdf.roundRect(4.12 * inch, y - 0.78 * inch, 3.15 * inch, 0.62 * inch, 6, fill=1, stroke=0)
        pdf.setFillColor(green)
        pdf.setFont("Helvetica-Bold", 8)
        pdf.drawString(1.02 * inch, y - 0.38 * inch, "EMAIL")
        pdf.drawString(4.32 * inch, y - 0.38 * inch, "PHONE")
        pdf.setFillColor(navy)
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(1.02 * inch, y - 0.59 * inch, "helpdesk@mvsu.edu")
        pdf.linkURL("mailto:helpdesk@mvsu.edu", (1.02 * inch, y - 0.64 * inch, 2.55 * inch, y - 0.42 * inch), relative=0)
        pdf.drawString(4.32 * inch, y - 0.59 * inch, "662-254-8404")

        y -= 1.15 * inch
        pdf.setFillColor(pale_green)
        pdf.roundRect(0.82 * inch, y - 1.15 * inch, width - 1.64 * inch, 1.05 * inch, 6, fill=1, stroke=0)
        pdf.setFillColor(navy)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(1.02 * inch, y - 0.32 * inch, "Include the following information in your support request:")
        pdf.setFont("Helvetica", 10)
        pdf.drawString(1.12 * inch, y - 0.58 * inch, "- Full name")
        pdf.drawString(1.12 * inch, y - 0.82 * inch, "- University ID")
        pdf.drawString(4.05 * inch, y - 0.58 * inch, "- Contact phone number")
        pdf.drawString(4.05 * inch, y - 0.82 * inch, "- Description of the issue")

        y -= 1.55 * inch
        pdf.setFillColor(pale_green)
        pdf.roundRect(0.82 * inch, y - 0.76 * inch, width - 1.64 * inch, 0.66 * inch, 6, fill=1, stroke=0)
        pdf.setFillColor(navy)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(1.02 * inch, y - 0.31 * inch, "Response time")
        wrapped("Most requests receive a response within 2-4 hours during business hours, Monday-Friday, 8:00 a.m.-5:00 p.m.", 1.02 * inch, y - 0.53 * inch, width - 2.05 * inch, size=9, leading=11)

        y -= 1.15 * inch
        pdf.setFillColor(pale_gold)
        pdf.roundRect(0.82 * inch, y - 0.86 * inch, width - 1.64 * inch, 0.76 * inch, 6, fill=1, stroke=0)
        pdf.setFillColor(gold)
        pdf.rect(0.82 * inch, y - 0.86 * inch, 4, 0.76 * inch, fill=1, stroke=0)
        pdf.setFillColor(navy)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(1.02 * inch, y - 0.32 * inch, "Security reminder")
        wrapped("Never include your password in an email, text message, or support request. MVSU staff will not ask you to send your password.", 1.02 * inch, y - 0.55 * inch, width - 2.05 * inch, size=9, leading=11)
        footer(f"Generated {document.generated_at}")
        pdf.save()
        return buffer.getvalue()

    def _write_pdf(self, job_id: str, artifact_id: str, pdf_bytes: bytes) -> Path:
        directory = self.audit.artifact_dir(job_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = self.audit.artifact_path(job_id, artifact_id)
        tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
        tmp.write_bytes(pdf_bytes)
        os.replace(tmp, path)
        return path

    def _write_zip(self, job: ImportJob) -> None:
        pdf_artifacts = [artifact for artifact in job.artifacts if artifact.get("kind") == "student_sso_pdf"]
        zip_path = self.audit.student_sso_zip_path(job.job_id)
        if not pdf_artifacts:
            if zip_path.exists():
                zip_path.unlink()
            return
        tmp = zip_path.with_name(f".{zip_path.name}.tmp-{os.getpid()}")
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            used_names: set[str] = set()
            for artifact in pdf_artifacts:
                artifact_id = str(artifact.get("artifact_id") or "")
                path = self.audit.artifact_path(job.job_id, artifact_id)
                if not path.exists():
                    continue
                name = str(artifact.get("download_filename") or f"{artifact_id}.pdf")
                original = name
                suffix = 2
                while name.casefold() in used_names:
                    stem = Path(original).stem
                    name = f"{stem}-{suffix}.pdf"
                    suffix += 1
                used_names.add(name.casefold())
                archive.write(path, arcname=name)
        os.replace(tmp, zip_path)

    def generate_for_job(self, job: ImportJob) -> dict[str, int]:
        created = 0
        failed = 0
        existing_ids = {
            str(artifact.get("artifact_id") or "")
            for artifact in job.artifacts
            if artifact.get("kind") == "student_sso_pdf"
        }

        for row in job.rows:
            if row.get("student_sso_artifact_id"):
                continue
            operation = document_operation(
                row,
                run_type=job.run_type,
                dry_run=job.dry_run,
                config=self.config,
            )
            if not operation:
                continue
            document = document_from_row(row, operation=operation)
            if document is None:
                failed += 1
                self.audit.append_issue(
                    job,
                    {
                        "code": "STUDENT_DOCUMENT_FAILED",
                        "student_id": student_number(row),
                        "message": "Student SSO document requires student ID, display name, username, and campus email",
                    },
                )
                continue

            artifact_id = uuid.uuid4().hex
            while artifact_id in existing_ids:
                artifact_id = uuid.uuid4().hex
            try:
                renderer = self.renderer or self._render_pdf
                pdf_bytes = renderer(document)
                path = self._write_pdf(job.job_id, artifact_id, pdf_bytes)
            except Exception as exc:
                failed += 1
                self.audit.append_issue(
                    job,
                    {
                        "code": "STUDENT_DOCUMENT_FAILED",
                        "student_id": document.student_id,
                        "message": f"Could not generate student SSO PDF: {exc}",
                    },
                )
                continue

            artifact = {
                "artifact_id": artifact_id,
                "kind": "student_sso_pdf",
                "student_id": document.student_id,
                "display_name": document.display_name,
                "media_type": "application/pdf",
                "size": path.stat().st_size,
                "download_filename": _safe_download_filename(document.student_id),
            }
            job.artifacts.append(artifact)
            row["student_sso_artifact_id"] = artifact_id
            existing_ids.add(artifact_id)
            created += 1

        try:
            self._write_zip(job)
        except Exception as exc:
            failed += 1
            self.audit.append_issue(
                job,
                {
                    "code": "STUDENT_DOCUMENT_ZIP_FAILED",
                    "message": f"Could not create student SSO ZIP: {exc}",
                },
            )

        job.document_summary = {
            "created": len([a for a in job.artifacts if a.get("kind") == "student_sso_pdf"]),
            "failed": failed,
        }
        return {"created": created, "failed": failed}
