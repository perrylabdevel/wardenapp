from __future__ import annotations

import logging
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
from app.config_store import password_reset_url
from app.audit.student_identity import campus_email, first_value, is_student_identity, student_number

_STATUS_OPERATIONS = {
    "CREATED": "create",
    "UPDATED": "update",
    "LINKED": "link",
    "MIGRATED": "migrate",
    "RENAMED": "rename",
}


def reset_label(reset_url: str) -> str:
    """A reset URL as it should be printed: no scheme, no trailing slash.

    Deliberately duplicated from `app.notifications.message` rather than
    imported. That module already imports from this package, and a document
    importing back out of it to shorten a string would tie the PDF renderer to
    the mail composer for no benefit.
    """
    return reset_url.split("://", 1)[-1].rstrip("/")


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
    #: Empty means "no self-service reset here" — the PDF then says only that
    #: the password is unchanged, matching what the mail says in that case.
    password_reset_url: str = ""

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


def document_from_row(
    row: dict[str, Any],
    *,
    operation: str,
    password_reset_url: str = "",
) -> StudentSsoDocument | None:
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
        password_reset_url=password_reset_url,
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
            from reportlab.lib.utils import ImageReader
            from reportlab.pdfbase.pdfmetrics import stringWidth
            from reportlab.pdfgen import canvas
        except ImportError as exc:
            raise RuntimeError(
                "ReportLab is not installed; install project requirements to generate student SSO PDFs"
            ) from exc

        from app.documents.theme import (
            LOGO_HEIGHT,
            LOGO_PATH,
            LOGO_WIDTH,
            Layout,
            Palette,
            Type,
            logo_available,
            register_fonts,
        )

        font = register_fonts()
        SANS = font["Sans"]
        SANS_MED = font["Sans-Medium"]
        SANS_SEMI = font["Sans-SemiBold"]
        SANS_BOLD = font["Sans-Bold"]
        SERIF = font["Serif"]
        MONO_MED = font["Mono-Medium"]
        MONO_SEMI = font["Mono-SemiBold"]

        buffer = BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=letter, pageCompression=1)
        pdf.setTitle(f"MVSU SSO Account — {document.display_name}")
        pdf.setAuthor("Mississippi Valley State University — Office of Information Technology")
        width, height = letter

        brand = colors.HexColor(Palette.BRAND)
        accent = colors.HexColor(Palette.ACCENT)
        heading = colors.HexColor(Palette.HEADING)
        body = colors.HexColor(Palette.BODY)
        muted = colors.HexColor(Palette.MUTED)
        tint = colors.HexColor(Palette.TINT)
        border = colors.HexColor(Palette.BORDER)
        border_soft = colors.HexColor(Palette.BORDER_SOFT)
        rule = colors.HexColor(Palette.RULE)

        margin = Layout.MARGIN
        content_width = Layout.CONTENT_WIDTH

        # Vertical rhythm inside a panel, measured from its top edge.
        PANEL_PAD_TOP = 22.0
        PANEL_PAD_BOTTOM = 16.0
        FIELD_VALUE_DROP = 20.0
        CAPTION_DROP = 19.2
        CAPTION_LEADING = 13.0
        FOOTER_RULE_Y = Layout.CARD_INSET_Y + 32.0
        SECTION_TITLE_DROP = 35.2

        # ------------------------------------------------------------------
        # primitives
        # ------------------------------------------------------------------

        def tracked(text: str, x: float, y: float, *, font_name: str, size: float, tracking: float) -> float:
            """Draw letter-spaced text and return the x position after it."""
            pdf.setFont(font_name, size)
            cursor = x
            for char in text:
                pdf.drawString(cursor, y, char)
                cursor += stringWidth(char, font_name, size) + tracking
            return cursor - tracking

        def tracked_width(text: str, *, font_name: str, size: float, tracking: float) -> float:
            if not text:
                return 0.0
            return stringWidth(text, font_name, size) + tracking * (len(text) - 1)

        def wrap_lines(text: str, max_width: float, font_name: str, size: float) -> list[str]:
            words = text.split()
            lines: list[str] = []
            current = ""
            for word in words:
                candidate = f"{current} {word}".strip()
                if stringWidth(candidate, font_name, size) <= max_width or not current:
                    current = candidate
                else:
                    lines.append(current)
                    current = word
            if current:
                lines.append(current)
            return lines

        def paragraph(
            text: str,
            x: float,
            y: float,
            max_width: float,
            *,
            font_name: str = "",
            size: float = Type.BODY,
            leading: float = Type.BODY_LEADING,
            color=body,
        ) -> float:
            """Draw wrapped copy and return the baseline below the last line."""
            font_name = font_name or SANS
            pdf.setFillColor(color)
            pdf.setFont(font_name, size)
            for line in wrap_lines(text, max_width, font_name, size):
                pdf.drawString(x, y, line)
                y -= leading
            return y

        def rich_line(segments: list[tuple[str, str]], x: float, y: float, size: float, color=body) -> float:
            """One line built from (text, font) runs — for inline mono/bold emphasis."""
            cursor = x
            pdf.setFillColor(color)
            for text, font_name in segments:
                pdf.setFont(font_name, size)
                pdf.drawString(cursor, y, text)
                cursor += stringWidth(text, font_name, size)
            return cursor

        def _wordmark(eyebrow_y: float) -> float:
            """Typeset stand-in for the lockup. Returns the divider x position."""
            pdf.setFillColor(colors.white)
            pdf.setFont(SERIF, 21)
            pdf.drawString(margin, eyebrow_y - 1.5, "MVSU")
            return margin + stringWidth("MVSU", SERIF, 21) + 16.0

        def masthead(*, tall: bool) -> float:
            """Deep green band. Returns the baseline where content may start."""
            band_height = Layout.MASTHEAD_HEIGHT if tall else 96.0
            band_bottom = height - Layout.CARD_INSET_Y - band_height
            pdf.setFillColor(brand)
            pdf.rect(
                Layout.CARD_INSET_X,
                band_bottom,
                width - (Layout.CARD_INSET_X * 2),
                band_height,
                fill=1,
                stroke=0,
            )

            eyebrow_y = height - Layout.CARD_INSET_Y - 58.8
            pdf.setFillColor(colors.white)

            # Institutional lockup, then a hairline rule, then the department.
            # The asset is white-on-transparent, so it composites straight onto
            # the masthead green.
            divider_x = margin + LOGO_WIDTH + 16.0
            if logo_available():
                try:
                    pdf.drawImage(
                        ImageReader(str(LOGO_PATH)),
                        margin,
                        eyebrow_y - 16.4,
                        width=LOGO_WIDTH,
                        height=LOGO_HEIGHT,
                        mask="auto",
                        preserveAspectRatio=True,
                        anchor="sw",
                    )
                except Exception as exc:  # pragma: no cover - unreadable asset
                    logging.getLogger("warden.documents").warning(
                        "Could not draw the MVSU lockup (%s); using the wordmark", exc
                    )
                    divider_x = _wordmark(eyebrow_y)
            else:
                divider_x = _wordmark(eyebrow_y)

            pdf.setFillColor(colors.white)
            pdf.rect(divider_x, eyebrow_y - 6.5, 0.8, 27.2, fill=1, stroke=0)
            tracked(
                "OFFICE OF INFORMATION TECHNOLOGY",
                divider_x + 16.6,
                eyebrow_y,
                font_name=SANS_SEMI,
                size=Type.EYEBROW,
                tracking=Type.EYEBROW_TRACKING,
            )
            return band_bottom

        def section(number: str, title: str, y: float) -> float:
            """Mono numeral plus a serif heading. Returns the next baseline."""
            pdf.setFillColor(accent)
            pdf.setFont(MONO_SEMI, Type.SECTION_NUMBER)
            pdf.drawString(margin, y, number)
            pdf.setFillColor(heading)
            pdf.setFont(SERIF, Type.SECTION_TITLE)
            pdf.drawString(margin + 23.7, y, title)
            return y - SECTION_TITLE_DROP

        def hairline(y: float) -> None:
            pdf.setFillColor(rule)
            pdf.rect(margin, y, content_width, 0.8, fill=1, stroke=0)

        def panel(x: float, top: float, panel_width: float, panel_height: float, *, strip: bool = True) -> None:
            """Rounded tinted panel with an optional darker header strip."""
            bottom = top - panel_height
            pdf.saveState()
            pdf.setFillColor(colors.white)
            pdf.setStrokeColor(border)
            pdf.setLineWidth(0.8)
            pdf.roundRect(x, bottom, panel_width, panel_height, Layout.PANEL_RADIUS, fill=1, stroke=1)
            if strip:
                # Clip to the rounded outline so the strip keeps the top corners.
                path = pdf.beginPath()
                path.roundRect(x, bottom, panel_width, panel_height, Layout.PANEL_RADIUS)
                pdf.clipPath(path, stroke=0)
                pdf.setFillColor(tint)
                pdf.rect(x, top - Layout.PANEL_STRIP, panel_width, Layout.PANEL_STRIP, fill=1, stroke=0)
                pdf.setFillColor(border_soft)
                pdf.rect(x, top - Layout.PANEL_STRIP, panel_width, 0.8, fill=1, stroke=0)
            pdf.restoreState()

        def field(label: str, x: float, y: float) -> float:
            """Tracked uppercase micro-label. Returns the value baseline."""
            pdf.setFillColor(muted)
            tracked(
                label,
                x,
                y,
                font_name=SANS_BOLD,
                size=Type.FIELD_LABEL,
                tracking=Type.FIELD_LABEL_TRACKING,
            )
            return y - 20.0

        def footer(left: str, right: str) -> None:
            baseline = Layout.CARD_INSET_Y + 18
            pdf.setFillColor(rule)
            pdf.rect(margin, FOOTER_RULE_Y, content_width, 0.8, fill=1, stroke=0)
            pdf.setFillColor(muted)
            pdf.setFont(SANS, 8.2)
            pdf.drawString(margin, baseline, left)
            pdf.drawRightString(width - margin, baseline, right)

        # ------------------------------------------------------------------
        # page one
        # ------------------------------------------------------------------

        band_bottom = masthead(tall=True)

        pdf.setFillColor(colors.white)
        pdf.setFont(SERIF, Type.TITLE)
        title_y = band_bottom + 118.4
        pdf.drawString(margin, title_y, "MVSU SSO Account")
        pdf.drawString(margin, title_y - Type.TITLE_LEADING, "Login Instructions")

        paragraph(
            "Your MVSU SSO account is used to access multiple university services — including "
            "email, campus Wi-Fi, university computers, and other MVSU online resources.",
            margin,
            band_bottom + 52.8,
            content_width,
            size=Type.LEAD,
            leading=Type.LEAD_LEADING,
            color=colors.white,
        )

        y = band_bottom - 57.6

        # --- 01 -----------------------------------------------------------
        y = section("01", "Accessing Your MVSU Email", y)
        y = rich_line(
            [
                ("You can access your MVSU email at ", SANS),
                ("outlook.office.com", SANS_SEMI),
                (" and sign in using your MVSU email address.", SANS),
            ],
            margin,
            y,
            Type.BODY,
        ) and y - 30.0

        # Credential panel — the two things a student must type exactly.
        column_gap = 24.0
        column_width = (content_width - column_gap) / 2
        left_x = margin + 16.8
        right_x = margin + column_width + column_gap
        caption_width = column_width - 16.8

        username = document.sam_account_name
        left_caption = f"Your username is just {username} — the part before the @ sign."
        # The handout mail calls this PDF "a printable copy of these
        # instructions", so the two have to agree about where a forgotten
        # password gets reset. The label is the bare host: this is a page
        # someone types from paper.
        right_caption = (
            "Use capital letters for your initials."
            if document.is_create
            else f"Forgotten it? Reset it at {reset_label(document.password_reset_url)}."
            if document.password_reset_url
            else "Keep using your current password."
        )

        # Size the panel to its copy: a long username wraps the caption to a
        # third line, and a fixed height would push it out of the box.
        caption_lines = max(
            len(wrap_lines(left_caption, caption_width, SANS, Type.CAPTION)),
            len(wrap_lines(right_caption, caption_width, SANS, Type.CAPTION)),
        )
        panel_top = y + 12
        panel_height = PANEL_PAD_TOP + FIELD_VALUE_DROP + CAPTION_DROP + (
            (caption_lines - 1) * CAPTION_LEADING
        ) + PANEL_PAD_BOTTOM
        panel(margin, panel_top, content_width, panel_height, strip=False)

        value_y = field("EMAIL ADDRESS", left_x, panel_top - PANEL_PAD_TOP)
        rich_line(
            [(document.campus_email, MONO_MED)],
            left_x,
            value_y,
            Type.FIELD_VALUE,
            color=heading,
        )
        paragraph(
            left_caption,
            left_x,
            value_y - CAPTION_DROP,
            caption_width,
            size=Type.CAPTION,
            leading=CAPTION_LEADING,
            color=muted,
        )

        value_y = field("TEMPORARY PASSWORD", right_x, panel_top - PANEL_PAD_TOP)
        if document.is_create:
            rich_line(
                [
                    ("University ID + ", SANS_MED),
                    ("@", MONO_MED),
                    (" + First Initial + Last Initial", SANS_MED),
                ],
                right_x,
                value_y,
                10.4,
                color=heading,
            )
            paragraph(
                right_caption,
                right_x,
                value_y - CAPTION_DROP,
                caption_width,
                size=Type.CAPTION,
                leading=CAPTION_LEADING,
                color=muted,
            )
        else:
            pdf.setFillColor(heading)
            pdf.setFont(SANS_MED, 10.4)
            pdf.drawString(right_x, value_y, "Your existing password has not changed.")
            paragraph(
                right_caption,
                right_x,
                value_y - CAPTION_DROP,
                caption_width,
                size=Type.CAPTION,
                leading=CAPTION_LEADING,
                color=muted,
            )

        y = panel_top - panel_height - 18.0

        # Worked example, so the formula is unambiguous.
        example_top = y
        example_label_y = example_top - Layout.PANEL_STRIP - 14.0
        example_height = (
            Layout.PANEL_STRIP + 14.0 + FIELD_VALUE_DROP + PANEL_PAD_BOTTOM
        )
        panel(margin, example_top, content_width, example_height, strip=True)

        pdf.setFillColor(muted)
        label_end = tracked(
            "EXAMPLE",
            left_x,
            example_top - 20.4,
            font_name=SANS_BOLD,
            size=Type.FIELD_LABEL,
            tracking=Type.FIELD_LABEL_TRACKING,
        )
        rich_line(
            [
                ("John Smith — University ID ", SANS),
                ("V00140346", MONO_MED),
            ],
            label_end + 12,
            example_top - 20.4,
            10.4,
            color=body,
        )

        example_value_y = field("USERNAME", left_x, example_label_y)
        pdf.setFillColor(heading)
        pdf.setFont(MONO_SEMI, Type.FIELD_VALUE)
        pdf.drawString(left_x, example_value_y, "John.Smith")

        field("EMAIL ADDRESS", right_x, example_label_y)
        rich_line(
            [("John.Smith", MONO_SEMI), ("@mvsu.edu", MONO_MED)],
            right_x,
            example_value_y,
            Type.FIELD_VALUE,
            color=heading,
        )

        y = example_top - example_height - 20.0
        y = paragraph(
            "After signing in, follow any prompts to change your password or complete account setup.",
            margin,
            y,
            content_width,
            size=10.6,
            leading=14.6,
        )

        # --- 02 -----------------------------------------------------------
        # Section 02 is the last block on the page, so lay it out from the
        # footer upwards: a long username adds a line here and a line to the
        # panel caption above, and the copy must not run under the rule.
        closing = (
            "Use the same MVSU SSO account to connect to campus Wi-Fi and to log in to university "
            f"computers. For these, sign in with your username — {username} — and your password, "
            "not your full email address."
        )
        closing_leading = 15.2
        closing_lines = len(wrap_lines(closing, content_width, SANS, 10.6))
        block_height = SECTION_TITLE_DROP + (closing_lines - 1) * closing_leading
        natural_top = y - 12.0
        # Never lower than the designed rhythm, never so low that copy hits the rule.
        section_top = max(natural_top, FOOTER_RULE_Y + 8.0 + block_height)

        hairline(section_top + 22.0)
        y = section("02", "Campus Wi-Fi & University Computers", section_top)
        y = paragraph(
            closing,
            margin,
            y,
            content_width,
            size=10.6,
            leading=closing_leading,
        )

        footer(
            "Mississippi Valley State University · Office of Information Technology",
            f"{document.student_id} · Page 1 of 2",
        )
        pdf.showPage()

        # ------------------------------------------------------------------
        # page two
        # ------------------------------------------------------------------

        band_bottom = masthead(tall=False)
        y = band_bottom - 57.6

        y = section("03", "Need Help?", y)
        y = paragraph(
            "If you cannot sign in, or you need help with your MVSU account, contact the IT Help Desk.",
            margin,
            y,
            content_width,
            size=Type.LEAD,
            leading=Type.LEAD_LEADING,
        )

        y -= 14.0
        contact_top = y
        contact_height = 52.0
        panel(margin, contact_top, content_width, contact_height, strip=False)

        value_y = field("EMAIL", left_x, contact_top - 24.0)
        pdf.setFillColor(heading)
        pdf.setFont(MONO_MED, Type.FIELD_VALUE)
        pdf.drawString(left_x, value_y, "helpdesk@mvsu.edu")
        pdf.linkURL(
            "mailto:helpdesk@mvsu.edu",
            (left_x, value_y - 4, left_x + 150, value_y + 12),
            relative=0,
        )

        y = contact_top - contact_height - 32.0

        y = section("04", "What to Include", y)
        pdf.setFillColor(body)
        pdf.setFont(SANS, Type.BODY)
        bullets = (
            "Your full name",
            "Your University ID",
            "A contact phone number",
            "A description of the issue",
        )
        bullet_y = y
        for index, item in enumerate(bullets):
            column_x = margin if index % 2 == 0 else margin + (content_width / 2)
            line_y = bullet_y - (index // 2) * 22.0
            pdf.setFillColor(accent)
            pdf.setFont(MONO_MED, Type.BODY)
            pdf.drawString(column_x, line_y, "—")
            pdf.setFillColor(body)
            pdf.setFont(SANS, Type.BODY)
            pdf.drawString(column_x + 16, line_y, item)
        y = bullet_y - 44.0 - 18.0

        y = paragraph(
            "Most requests receive a response within two to four hours during business hours, "
            "Monday to Friday, 8:00 a.m. to 5:00 p.m.",
            margin,
            y,
            content_width,
            size=Type.SMALL,
            leading=Type.SMALL_LEADING,
            color=muted,
        )

        # --- security note --------------------------------------------------
        y -= 20.0
        note_top = y
        note_height = 68.0
        pdf.saveState()
        pdf.setFillColor(tint)
        pdf.setStrokeColor(border)
        pdf.setLineWidth(0.8)
        pdf.roundRect(
            margin,
            note_top - note_height,
            content_width,
            note_height,
            Layout.PANEL_RADIUS,
            fill=1,
            stroke=1,
        )
        pdf.setFillColor(brand)
        pdf.rect(margin, note_top - note_height + 8, 3, note_height - 16, fill=1, stroke=0)
        pdf.restoreState()

        pdf.setFillColor(heading)
        pdf.setFont(SANS_SEMI, 10.4)
        pdf.drawString(left_x, note_top - 24.0, "Never share your password")
        paragraph(
            "MVSU staff will never ask for your password. Do not include it in an email, a text "
            "message, or a support request.",
            left_x,
            note_top - 41.0,
            content_width - 33.6,
            size=Type.SMALL,
            leading=13.2,
            color=body,
        )

        footer(
            f"Generated {document.generated_at}",
            f"{document.student_id} · Page 2 of 2",
        )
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

    def render_and_store(self, job: ImportJob, document: StudentSsoDocument) -> dict[str, Any]:
        """Render one document into the job's artifact directory and record it.

        The unit `generate_for_job` repeats per eligible row, exposed on its own
        so an operator-initiated dispatch can produce the same PDF without
        pretending to be an import status.
        """
        existing_ids = {
            str(artifact.get("artifact_id") or "")
            for artifact in job.artifacts
        }
        artifact_id = uuid.uuid4().hex
        while artifact_id in existing_ids:
            artifact_id = uuid.uuid4().hex

        renderer = self.renderer or self._render_pdf
        pdf_bytes = renderer(document)
        path = self._write_pdf(job.job_id, artifact_id, pdf_bytes)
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
        return artifact

    def write_zip(self, job: ImportJob) -> None:
        """Rebuild the job's PDF bundle. Safe to call with no artifacts."""
        self._write_zip(job)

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
            document = document_from_row(
                row,
                operation=operation,
                password_reset_url=password_reset_url(self.config),
            )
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

            try:
                artifact = self.render_and_store(job, document)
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

            row["student_sso_artifact_id"] = artifact["artifact_id"]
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
