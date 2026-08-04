"""Compose the account-created notice.

The body carries a password *formula*, never a password. Passwords are not
serialized into reports or artifacts anywhere in Warden, and a message to an
address the university has not verified is the last place to start.
"""

from __future__ import annotations

import base64
import html
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Attachment:
    filename: str
    content_bytes: bytes
    media_type: str = "application/pdf"

    def to_graph(self) -> dict[str, str]:
        return {
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": self.filename,
            "contentType": self.media_type,
            "contentBytes": base64.b64encode(self.content_bytes).decode("ascii"),
        }


@dataclass(frozen=True)
class NotificationMessage:
    to_address: str
    from_address: str
    reply_to: str
    subject: str
    body_text: str
    body_html: str
    attachments: tuple[Attachment, ...] = field(default_factory=tuple)

    def to_graph_payload(self) -> dict[str, object]:
        message: dict[str, object] = {
            "subject": self.subject,
            "body": {"contentType": "HTML", "content": self.body_html},
            "toRecipients": [{"emailAddress": {"address": self.to_address}}],
        }
        if self.reply_to:
            message["replyTo"] = [{"emailAddress": {"address": self.reply_to}}]
        if self.attachments:
            message["attachments"] = [item.to_graph() for item in self.attachments]
        return {"message": message, "saveToSentItems": True}


def password_formula_hint() -> str:
    return "your student ID, then @, then your initials in capitals"


def _greeting(display_name: str) -> str:
    return f"Hello {display_name}," if display_name else "Hello,"


def next_steps_sentences(*, force_password_change: bool, has_attachment: bool) -> list[str]:
    """The two claims the notice makes about what happens next.

    Both are only true under conditions set elsewhere, so neither is hardcoded.
    The password prompt appears only when the import set `pwdLastSet=0`
    (`import.force_password_change`), and the guide is only "attached" when a
    PDF actually went along with the message.
    """
    sentences: list[str] = []
    if force_password_change:
        sentences.append("You will be asked to change the temporary password when you first sign in.")
    else:
        sentences.append("For your security, please change the temporary password after you sign in.")
    if has_attachment:
        sentences.append("The attached guide walks through signing in and setting up your account.")
    return sentences


def compose(
    *,
    display_name: str,
    sam_account_name: str,
    campus_email: str,
    to_address: str,
    from_address: str,
    reply_to: str,
    subject: str,
    help_desk: str,
    force_password_change: bool = False,
    attachments: tuple[Attachment, ...] = (),
) -> NotificationMessage:
    """Build the notice.

    It opens by naming the institution and why the mail arrived. Warden cannot
    verify that the source address belongs to the person the account is for, so
    anyone who receives one in error — a parent, a school administrator — needs
    to know what it is and whom to contact without opening the attachment.
    """
    next_steps = next_steps_sentences(
        force_password_change=force_password_change,
        has_attachment=bool(attachments),
    )
    lines = [
        _greeting(display_name),
        "",
        "Mississippi Valley State University has created your account. "
        "You are receiving this at the personal address on file with the university.",
        "",
        f"Username: {sam_account_name}",
        f"Campus email: {campus_email}",
        f"Temporary password: {password_formula_hint()}",
        "",
        *next_steps,
        "",
        f"If you were not expecting this message, please contact the Help Desk at {help_desk}.",
        "",
        "MVSU Office of Information Technology",
        f"{help_desk}",
    ]
    body_text = "\n".join(lines)

    rows = "".join(
        f"<tr><th align='left' style='padding:4px 16px 4px 0'>{html.escape(label)}</th>"
        f"<td style='padding:4px 0'><code>{html.escape(value)}</code></td></tr>"
        for label, value in (
            ("Username", sam_account_name),
            ("Campus email", campus_email),
        )
    )
    body_html = (
        "<div style=\"font-family:Segoe UI,Helvetica,Arial,sans-serif;font-size:15px;color:#1f2933\">"
        f"<p>{html.escape(_greeting(display_name))}</p>"
        "<p>Mississippi Valley State University has created your account. "
        "You are receiving this at the personal address on file with the university.</p>"
        f"<table style='border-collapse:collapse;margin:16px 0'>{rows}</table>"
        f"<p><strong>Temporary password:</strong> {html.escape(password_formula_hint())}</p>"
        f"<p>{html.escape(' '.join(next_steps))}</p>"
        "<p>If you were not expecting this message, please contact the Help Desk at "
        f"<a href=\"mailto:{html.escape(help_desk)}\">{html.escape(help_desk)}</a>.</p>"
        "<p style='color:#616e7c;font-size:13px'>MVSU Office of Information Technology<br>"
        f"<a href=\"mailto:{html.escape(help_desk)}\">{html.escape(help_desk)}</a></p>"
        "</div>"
    )

    return NotificationMessage(
        to_address=to_address,
        from_address=from_address,
        reply_to=reply_to,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        attachments=attachments,
    )


def compose_sso_document(
    *,
    display_name: str,
    sam_account_name: str,
    campus_email: str,
    to_address: str,
    from_address: str,
    reply_to: str,
    subject: str,
    help_desk: str,
    new_account: bool = False,
    note: str = "",
    attachments: tuple[Attachment, ...] = (),
) -> NotificationMessage:
    """Build the on-demand SSO handout mail.

    Deliberately not `compose()`. That message opens with "the university has
    created your account", which is a claim about *when* — true immediately
    after a live create and false a semester later, when the Help Desk is
    re-sending the handout to someone who cannot sign in. `new_account` restores
    the create wording for the case where it is still true (a resend for an
    account made minutes ago), and nothing else changes.

    Like `compose()`, this carries the password *formula* at most, never a
    password, and only when the account is genuinely new: an existing account's
    password is not knowable here and must not be guessed at.
    """
    opening = (
        "Mississippi Valley State University has created your account."
        if new_account
        else "Here are the sign-in instructions for your MVSU SSO account."
    )
    credential_lines = [
        f"Username: {sam_account_name}",
        f"Campus email: {campus_email}",
    ]
    if new_account:
        credential_lines.append(f"Temporary password: {password_formula_hint()}")

    closing_steps = (
        next_steps_sentences(force_password_change=False, has_attachment=bool(attachments))
        if new_account
        else (
            ["The attached guide walks through signing in and setting up your account."]
            if attachments
            else []
        )
    )

    lines = [
        _greeting(display_name),
        "",
        opening,
        "",
        *credential_lines,
        "",
        *([note, ""] if note else []),
        *closing_steps,
        *([""] if closing_steps else []),
        f"If you were not expecting this message, please contact the Help Desk at {help_desk}.",
        "",
        "MVSU Office of Information Technology",
        f"{help_desk}",
    ]
    body_text = "\n".join(lines)

    rows = "".join(
        f"<tr><th align='left' style='padding:4px 16px 4px 0'>{html.escape(label)}</th>"
        f"<td style='padding:4px 0'><code>{html.escape(value)}</code></td></tr>"
        for label, value in (
            ("Username", sam_account_name),
            ("Campus email", campus_email),
        )
    )
    password_html = (
        f"<p><strong>Temporary password:</strong> {html.escape(password_formula_hint())}</p>"
        if new_account
        else ""
    )
    note_html = f"<p>{html.escape(note)}</p>" if note else ""
    steps_html = f"<p>{html.escape(' '.join(closing_steps))}</p>" if closing_steps else ""
    body_html = (
        "<div style=\"font-family:Segoe UI,Helvetica,Arial,sans-serif;font-size:15px;color:#1f2933\">"
        f"<p>{html.escape(_greeting(display_name))}</p>"
        f"<p>{html.escape(opening)}</p>"
        f"<table style='border-collapse:collapse;margin:16px 0'>{rows}</table>"
        f"{password_html}"
        f"{note_html}"
        f"{steps_html}"
        "<p>If you were not expecting this message, please contact the Help Desk at "
        f"<a href=\"mailto:{html.escape(help_desk)}\">{html.escape(help_desk)}</a>.</p>"
        "<p style='color:#616e7c;font-size:13px'>MVSU Office of Information Technology<br>"
        f"<a href=\"mailto:{html.escape(help_desk)}\">{html.escape(help_desk)}</a></p>"
        "</div>"
    )

    return NotificationMessage(
        to_address=to_address,
        from_address=from_address,
        reply_to=reply_to,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        attachments=attachments,
    )
