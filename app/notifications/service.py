"""Notify people that their account exists, after a live create.

Runs immediately after `StudentSsoDocumentService.generate_for_job`, and depends
on it: the PDF this attaches is the artifact that pass already wrote.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.audit.logger import AuditLogger, ImportJob
from app.audit.student_identity import campus_email, first_value, is_student_identity, student_number
from app.notifications.addresses import resolve_address
from app.notifications.message import Attachment, compose
from app.notifications.sender import NotificationSender, SendResult

logger = logging.getLogger(__name__)

STATUS_SENT = "SENT"
STATUS_NO_ADDRESS = "NO_PERSONAL_EMAIL"
STATUS_SKIPPED_DRY_RUN = "SKIPPED_DRY_RUN"
STATUS_SKIPPED_DISABLED = "SKIPPED_DISABLED"
STATUS_NOT_SENT_CAP = "NOT_SENT_CAP"
STATUS_NOT_ATTEMPTED = "NOT_ATTEMPTED"
STATUS_FAILED = "FAILED"

#: Notification is create-only in v1. The SSO PDF is generated for several other
#: operations, but "your account has been created" is only true for one of them.
NOTIFY_RUN_TYPES: frozenset[str] = frozenset({"import", "user_create"})

DEFAULT_SUBJECT = "Your MVSU account is ready"
DEFAULT_FROM = "helpdesk@mvsu.edu"


def notification_config(config: dict[str, Any]) -> dict[str, Any]:
    notifications = config.get("notifications", {}) or {}
    return notifications.get("account_created", {}) or {}


def _safe_attachment_name(sam_account_name: str, student_id: str) -> str:
    import re

    stem = sam_account_name or student_id or "account"
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", stem).strip("-") or "account"
    return f"MVSU-Account-{safe}.pdf"


class AccountNotificationService:
    def __init__(
        self,
        config: dict[str, Any],
        audit: AuditLogger,
        *,
        sender: NotificationSender | None = None,
    ) -> None:
        self.config = config
        self.audit = audit
        self.sender = sender

    # ------------------------------------------------------------------
    # eligibility
    # ------------------------------------------------------------------

    def _row_eligible(self, row: dict[str, Any]) -> bool:
        """Created, student, and holding the PDF this notice attaches."""
        if str(row.get("status") or "").upper() != "CREATED":
            return False
        if not is_student_identity(row):
            return False
        return bool(row.get("student_sso_artifact_id"))

    def _attachment_for(self, job: ImportJob, row: dict[str, Any]) -> Attachment | None:
        artifact_id = str(row.get("student_sso_artifact_id") or "")
        if not artifact_id:
            return None
        path: Path = self.audit.artifact_path(job.job_id, artifact_id)
        if not path.exists():
            return None
        sam = first_value(row, ("sam_account_name",))
        return Attachment(
            filename=_safe_attachment_name(sam, student_number(row)),
            content_bytes=path.read_bytes(),
        )

    # ------------------------------------------------------------------
    # main pass
    # ------------------------------------------------------------------

    def notify_for_job(self, job: ImportJob) -> dict[str, int]:
        cfg = notification_config(self.config)
        counts = {"sent": 0, "failed": 0, "no_address": 0, "skipped": 0}

        if job.run_type not in NOTIFY_RUN_TYPES:
            return counts

        candidates = [row for row in job.rows if self._row_eligible(row)]
        if not candidates:
            job.notification_summary = counts
            return counts

        # A dry run must never send. This is checked before anything else that
        # could reach the network, and is the invariant most worth protecting:
        # a preview that mails 1,000 students cannot be taken back.
        if job.dry_run or job.run_type == "preview":
            for row in candidates:
                row["notification_status"] = STATUS_SKIPPED_DRY_RUN
            counts["skipped"] = len(candidates)
            job.notification_summary = counts
            return counts

        if not cfg.get("enabled", False):
            for row in candidates:
                row["notification_status"] = STATUS_SKIPPED_DISABLED
            counts["skipped"] = len(candidates)
            job.notification_summary = counts
            return counts

        allow_work1 = bool(cfg.get("allow_work1", False))
        attach_pdf = bool(cfg.get("attach_sso_pdf", True))
        # What the message may promise about signing in. `force_password_change`
        # is what sets pwdLastSet=0 during the create, so it is what decides
        # whether the recipient actually gets a change-password prompt. It is
        # read per run rather than per row, matching how the import applies it.
        force_password_change = bool(
            (self.config.get("import", {}) or {}).get("force_password_change", False)
        )
        from_address = str(cfg.get("from_address") or DEFAULT_FROM).strip()
        reply_to = str(cfg.get("reply_to") or from_address).strip()
        subject = str(cfg.get("subject") or DEFAULT_SUBJECT)
        max_per_run = int(cfg.get("max_per_run", 250) or 0)
        stop_after_failures = int(cfg.get("stop_after_failures", 5) or 0)

        sender = self.sender
        if sender is None:
            sender = self._build_sender(job)
            if sender is None:
                for row in candidates:
                    row["notification_status"] = STATUS_FAILED
                counts["failed"] = len(candidates)
                job.notification_summary = counts
                return counts

        consecutive_failures = 0
        attempted = 0

        for row in candidates:
            resolved = resolve_address(row, config=self.config, allow_work1=allow_work1)
            if not resolved:
                # Expected for ~7% of a real roster. Recorded as a work list for
                # the Help Desk, not as a failure — the account was created fine.
                row["notification_status"] = STATUS_NO_ADDRESS
                row["notification_address"] = ""
                counts["no_address"] += 1
                continue

            if max_per_run and attempted >= max_per_run:
                row["notification_status"] = STATUS_NOT_SENT_CAP
                row["notification_address"] = resolved.address
                counts["skipped"] += 1
                continue

            attachments: tuple[Attachment, ...] = ()
            if attach_pdf:
                attachment = self._attachment_for(job, row)
                if attachment is not None:
                    attachments = (attachment,)

            message = compose(
                display_name=first_value(row, ("display_name",)),
                sam_account_name=first_value(row, ("sam_account_name",)),
                campus_email=campus_email(row),
                to_address=resolved.address,
                from_address=from_address,
                reply_to=reply_to,
                subject=subject,
                help_desk=from_address,
                force_password_change=force_password_change,
                attachments=attachments,
            )

            attempted += 1
            row["notification_address"] = resolved.address
            row["notification_source"] = resolved.source
            # What else the row offered. One message goes to one person, so the
            # rest are recorded rather than used — otherwise a cell holding a
            # student's address and a parent's looks identical in the report to
            # a cell holding one address, and nobody can tell which was picked.
            if resolved.alternates:
                row["notification_alternates"] = ", ".join(resolved.alternates)
            try:
                result = sender.send(message)
            except Exception as exc:  # transport blew up rather than declining
                result = SendResult(sent=False, detail=str(exc))

            if result.sent:
                row["notification_status"] = STATUS_SENT
                counts["sent"] += 1
                consecutive_failures = 0
                continue

            # A send failure never demotes a successful AD create. The account
            # exists; only the notice about it did not arrive.
            row["notification_status"] = STATUS_FAILED
            row["notification_error"] = result.detail
            counts["failed"] += 1
            consecutive_failures += 1
            self.audit.append_issue(
                job,
                {
                    "code": "ACCOUNT_NOTIFICATION_FAILED",
                    "student_id": student_number(row),
                    "message": f"Could not email {resolved.address}: {result.detail}",
                },
            )
            if stop_after_failures and consecutive_failures >= stop_after_failures:
                self.audit.append_issue(
                    job,
                    {
                        "code": "ACCOUNT_NOTIFICATION_ABORTED",
                        "message": (
                            f"Stopped after {consecutive_failures} consecutive send failures; "
                            "remaining rows were not attempted"
                        ),
                    },
                )
                break

        # Rows after an abort were never looked at; say that rather than
        # borrowing a status that claims a reason we did not establish.
        for row in candidates:
            if not row.get("notification_status"):
                row["notification_status"] = STATUS_NOT_ATTEMPTED
                counts["skipped"] += 1

        job.notification_summary = counts
        return counts

    def _build_sender(self, job: ImportJob) -> NotificationSender | None:
        from app.notifications.sender import graph_sender_from_settings

        sender = graph_sender_from_settings()
        if sender is None:
            self.audit.append_issue(
                job,
                {
                    "code": "ACCOUNT_NOTIFICATION_FAILED",
                    "message": (
                        "Account notification is enabled but Graph credentials are incomplete; "
                        "no notices were sent"
                    ),
                },
            )
            logger.warning("Account notification enabled without complete Graph credentials")
            return None
        return sender
