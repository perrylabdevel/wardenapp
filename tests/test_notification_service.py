"""Notification pass over a finished job.

The invariants worth protecting: a dry run never sends, a send failure never
demotes a successful AD create, and no password ever reaches the wire.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.audit.logger import AuditLogger, ImportJob
from app.notifications.sender import SendResult
from app.notifications.service import (
    STATUS_FAILED,
    STATUS_NO_ADDRESS,
    STATUS_NOT_ATTEMPTED,
    STATUS_NOT_SENT_CAP,
    STATUS_SENT,
    STATUS_SKIPPED_DISABLED,
    STATUS_SKIPPED_DRY_RUN,
    AccountNotificationService,
)


class RecordingSender:
    def __init__(self, result: SendResult | None = None, *, raises: Exception | None = None):
        self.sent = []
        self.result = result or SendResult(sent=True)
        self.raises = raises

    def send(self, message):
        self.sent.append(message)
        if self.raises:
            raise self.raises
        return self.result


def config(**overrides):
    account = {
        "enabled": True,
        "from_address": "helpdesk@mvsu.edu",
        "reply_to": "helpdesk@mvsu.edu",
        "subject": "Your MVSU account is ready",
        "attach_sso_pdf": True,
        "allow_work1": False,
        "max_per_run": 250,
        "stop_after_failures": 5,
    }
    account.update(overrides)
    return {
        "domains": {"student": "mvsu.edu", "staff": "mvsu.edu"},
        "notifications": {"account_created": account},
    }


def make_row(**overrides):
    row = {
        "status": "CREATED",
        "user_type": "student",
        "display_name": "Adelyn Kirkland",
        "sam_account_name": "adelyn.kirkland",
        "mail": "adelyn.kirkland@mvsu.edu",
        "extension_attribute3": "V00194963",
        "finaid": "adelynkirkland13@example.com",
        "work1": "",
        "student_sso_artifact_id": "artifact1",
    }
    row.update(overrides)
    return row


@pytest.fixture
def audit(tmp_path: Path) -> AuditLogger:
    return AuditLogger(tmp_path / "audit")


def make_job(audit: AuditLogger, rows, *, dry_run=False, run_type="import") -> ImportJob:
    job = audit.create_job(dry_run=dry_run, source_files=["roster.csv"], run_type=run_type)
    job.rows = rows
    for row in rows:
        artifact_id = row.get("student_sso_artifact_id")
        if not artifact_id:
            continue
        path = audit.artifact_path(job.job_id, artifact_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-1.4 fake")
    return job


def visible_attachments(message):
    """The attachments a recipient actually sees.

    The MVSU lockup rides along as an inline `cid:` image the HTML masthead
    references — part of the message, not a file anyone opens. These tests were
    written before it existed and counted the raw tuple, so a mail showing one
    attachment read as two. Counting what a mail client would show is both the
    fix and the better assertion.
    """
    return tuple(a for a in message.attachments if not a.is_inline)


def inline_attachments(message):
    return tuple(a for a in message.attachments if a.is_inline)


def test_sends_to_the_finaid_address_with_the_pdf_attached(audit):
    job = make_job(audit, [make_row()])
    sender = RecordingSender()

    counts = AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert counts["sent"] == 1
    assert job.rows[0]["notification_status"] == STATUS_SENT
    assert job.rows[0]["notification_address"] == "adelynkirkland13@example.com"
    message = sender.sent[0]
    assert message.to_address == "adelynkirkland13@example.com"
    assert message.from_address == "helpdesk@mvsu.edu"
    assert message.reply_to == "helpdesk@mvsu.edu"
    attached = visible_attachments(message)
    assert len(attached) == 1
    assert attached[0].content_bytes == b"%PDF-1.4 fake"
    assert attached[0].filename == "MVSU-Account-adelyn.kirkland.pdf"


def test_dry_run_never_sends(audit):
    """A preview that mails a thousand students cannot be taken back."""
    job = make_job(audit, [make_row()], dry_run=True)
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []
    assert job.rows[0]["notification_status"] == STATUS_SKIPPED_DRY_RUN


def test_disabled_config_never_sends(audit):
    job = make_job(audit, [make_row()])
    sender = RecordingSender()

    AccountNotificationService(config(enabled=False), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []
    assert job.rows[0]["notification_status"] == STATUS_SKIPPED_DISABLED


def test_row_without_personal_address_is_a_work_list_not_a_failure(audit):
    job = make_job(audit, [make_row(finaid="", work1="")])
    sender = RecordingSender()

    counts = AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []
    assert counts["no_address"] == 1
    assert counts["failed"] == 0
    assert job.rows[0]["notification_status"] == STATUS_NO_ADDRESS
    # The account itself was created successfully and must still say so.
    assert job.rows[0]["status"] == "CREATED"


def test_work1_only_row_is_skipped_by_default(audit):
    job = make_job(audit, [make_row(finaid="", work1="Parentcontact22@example.net")])
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []
    assert job.rows[0]["notification_status"] == STATUS_NO_ADDRESS


def test_send_failure_does_not_demote_the_ad_result(audit):
    job = make_job(audit, [make_row()])
    sender = RecordingSender(SendResult(sent=False, detail="ErrorAccessDenied: no mailbox"))

    counts = AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert counts["failed"] == 1
    assert job.rows[0]["notification_status"] == STATUS_FAILED
    assert job.rows[0]["status"] == "CREATED"
    assert any(issue["code"] == "ACCOUNT_NOTIFICATION_FAILED" for issue in job.issues)


def test_transport_exception_is_contained(audit):
    job = make_job(audit, [make_row()])
    sender = RecordingSender(raises=RuntimeError("connection reset"))

    counts = AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert counts["failed"] == 1
    assert job.rows[0]["status"] == "CREATED"
    assert "connection reset" in job.rows[0]["notification_error"]


def test_run_stops_after_consecutive_failures(audit):
    rows = [make_row(sam_account_name=f"user{n}", student_sso_artifact_id=f"a{n}") for n in range(6)]
    job = make_job(audit, rows)
    sender = RecordingSender(SendResult(sent=False, detail="throttled"))

    AccountNotificationService(
        config(stop_after_failures=2), audit, sender=sender
    ).notify_for_job(job)

    assert len(sender.sent) == 2
    assert job.rows[2]["notification_status"] == STATUS_NOT_ATTEMPTED
    assert any(issue["code"] == "ACCOUNT_NOTIFICATION_ABORTED" for issue in job.issues)


def test_per_run_cap_limits_sends(audit):
    rows = [make_row(sam_account_name=f"user{n}", student_sso_artifact_id=f"a{n}") for n in range(4)]
    job = make_job(audit, rows)
    sender = RecordingSender()

    counts = AccountNotificationService(config(max_per_run=2), audit, sender=sender).notify_for_job(job)

    assert len(sender.sent) == 2
    assert counts["sent"] == 2
    assert job.rows[2]["notification_status"] == STATUS_NOT_SENT_CAP
    assert job.rows[3]["notification_status"] == STATUS_NOT_SENT_CAP


def test_only_created_rows_are_notified(audit):
    rows = [
        make_row(status="UPDATED"),
        make_row(status="FAILED"),
        make_row(status="SKIPPED"),
    ]
    job = make_job(audit, rows)
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []


def test_staff_rows_are_not_notified(audit):
    """The staff export has no personal-address column to notify from."""
    job = make_job(audit, [make_row(user_type="staff")])
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []


def test_rows_without_a_generated_pdf_are_not_notified(audit):
    job = make_job(audit, [make_row(student_sso_artifact_id="")])
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []


def test_non_create_run_types_are_not_notified(audit):
    job = make_job(audit, [make_row(status="RENAMED")], run_type="user_rename")
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert sender.sent == []


def test_no_password_reaches_the_message(audit):
    """Passwords are never serialized into artifacts, and least of all into mail
    bound for an address the university has not verified."""
    job = make_job(audit, [make_row(password="V00194963@AK")])
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    message = sender.sent[0]
    blob = f"{message.subject} {message.body_text} {message.body_html}"
    assert "V00194963@AK" not in blob
    assert "helpdesk@mvsu.edu" in message.body_text


def test_password_prompt_wording_follows_the_import_setting(audit):
    """The claim in the mail has to match what the create actually did."""
    job = make_job(audit, [make_row()])
    sender = RecordingSender()
    cfg = config()
    cfg["import"] = {"force_password_change": True}

    AccountNotificationService(cfg, audit, sender=sender).notify_for_job(job)

    assert "You will be asked to change the temporary password" in sender.sent[0].body_text


def test_no_password_prompt_promised_when_the_import_does_not_force_one(audit):
    job = make_job(audit, [make_row()])
    sender = RecordingSender()
    cfg = config()
    cfg["import"] = {"force_password_change": False}

    AccountNotificationService(cfg, audit, sender=sender).notify_for_job(job)

    assert "You will be asked to change" not in sender.sent[0].body_text


def test_missing_import_config_does_not_promise_a_prompt(audit):
    """No import block at all must behave like the shipped default (false)."""
    job = make_job(audit, [make_row()])
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert "You will be asked to change" not in sender.sent[0].body_text


def test_body_does_not_mention_an_attachment_when_attaching_is_off(audit):
    job = make_job(audit, [make_row()])
    sender = RecordingSender()

    AccountNotificationService(
        config(attach_sso_pdf=False), audit, sender=sender
    ).notify_for_job(job)

    message = sender.sent[0]
    assert visible_attachments(message) == ()
    assert "attached" not in message.body_text


def test_summary_is_recorded_on_the_job(audit):
    rows = [make_row(), make_row(finaid="", student_sso_artifact_id="a2")]
    job = make_job(audit, rows)

    AccountNotificationService(config(), audit, sender=RecordingSender()).notify_for_job(job)

    assert job.notification_summary["sent"] == 1
    assert job.notification_summary["no_address"] == 1


def test_the_masthead_logo_is_inline_and_not_a_file_to_open() -> None:
    """The lockup is part of the body, not a second thing in the paperclip.

    Attached rather than embedded, it arrives beside a student's credentials as
    a stray `mvsu-logo.png`, and the masthead in the body renders as a broken
    image — one flag on the attachment is the difference.
    """
    from app.notifications.message import LOGO_CONTENT_ID, logo_inline_attachment

    logo = logo_inline_attachment()
    if logo is None:
        pytest.skip("the logo asset is not vendored in this checkout")

    assert logo.is_inline is True
    assert logo.content_id == LOGO_CONTENT_ID
    assert logo.media_type == "image/png"


def test_the_body_references_the_logo_it_attaches(audit) -> None:
    """An inline attachment nothing points at is just a bigger message."""
    from app.notifications.message import LOGO_CONTENT_ID, logo_inline_attachment

    if logo_inline_attachment() is None:
        pytest.skip("the logo asset is not vendored in this checkout")

    job = make_job(audit, [make_row()])
    sender = RecordingSender()
    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    message = sender.sent[0]
    assert len(inline_attachments(message)) == 1
    assert f"cid:{LOGO_CONTENT_ID}" in message.body_html


def test_a_row_with_two_addresses_is_mailed_and_says_which_one(audit) -> None:
    """Before the split it was counted as having no address and skipped."""
    job = make_job(audit, [make_row(finaid="adelynkirkland13@example.com, parent@example.org")])
    sender = RecordingSender()

    counts = AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert counts["sent"] == 1
    assert counts["no_address"] == 0
    assert sender.sent[0].to_address == "adelynkirkland13@example.com"
    assert job.rows[0]["notification_address"] == "adelynkirkland13@example.com"
    assert job.rows[0]["notification_alternates"] == "parent@example.org"


def test_only_one_message_goes_out_however_many_addresses_a_row_carries(audit) -> None:
    """The second address may be a parent's. One message, to one person."""
    job = make_job(audit, [make_row(finaid="a@example.org; b@example.org; c@example.org")])
    sender = RecordingSender()

    AccountNotificationService(config(), audit, sender=sender).notify_for_job(job)

    assert len(sender.sent) == 1
    assert sender.sent[0].to_address == "a@example.org"
