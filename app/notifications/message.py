"""Compose the account-created notice.

The body carries a password *formula*, never a password. Passwords are not
serialized into reports or artifacts anywhere in Warden, and a message to an
address the university has not verified is the last place to start.
"""

from __future__ import annotations

import base64
import html
import textwrap
from dataclasses import dataclass, field
from typing import Any

from app.config_store import DEFAULT_PASSWORD_RESET_URL
from app.documents.theme import LOGO_PATH, logo_available


@dataclass(frozen=True)
class Attachment:
    filename: str
    content_bytes: bytes
    media_type: str = "application/pdf"
    content_id: str | None = None
    is_inline: bool = False

    def to_graph(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": self.filename,
            "contentType": self.media_type,
            "contentBytes": base64.b64encode(self.content_bytes).decode("ascii"),
        }
        if self.content_id:
            payload["contentId"] = self.content_id
        if self.is_inline:
            payload["isInline"] = True
        return payload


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


#: What the temporary password is *made of*. Never the password itself.
#:
#: "University ID" rather than "student ID": it is what the PDF has always
#: called it, and the handout goes to staff, whose extensionAttribute3 holds an
#: employee ID. The two messages disagreeing about the name of the same number
#: was a small thing that cost a Help Desk call to explain.
def password_formula_hint() -> str:
    return "your University ID, then @, then your initials in capitals"


#: What the message may say about the password, as one fact rather than two
#: booleans. `NEW_FORCED` is only true when the import wrote pwdLastSet=0
#: (`import.force_password_change`), which is what actually produces the prompt.
PASSWORD_NEW_FORCED = "new_forced"
PASSWORD_NEW = "new"
PASSWORD_UNCHANGED = "unchanged"


def password_reset_sentences(reset_url: str, help_desk: str) -> list[str]:
    """What to tell someone who has forgotten a password Warden did not set.

    Self-service first, the Help Desk as the fallback it actually is. The second
    sentence is not padding: a reset needs security info — a phone number or an
    alternate address — registered *beforehand*, and someone who never
    registered any cannot complete the flow no matter how clear the link is.
    That is the population that used to be the whole audience for this
    paragraph, so it keeps a route.
    """
    if not reset_url:
        return [f"If you cannot remember it, email {help_desk} and we will reset it."]
    return [
        f"Forgotten it? Reset it yourself at {_reset_label(reset_url)}.",
        "You will be asked to confirm your identity using the phone number or "
        "alternate email in your security info.",
        f"If you have not set that up, or it is out of date, email {help_desk}.",
    ]


def _reset_label(reset_url: str) -> str:
    """The URL as a reader should see it: no scheme, no trailing slash."""
    return reset_url.split("://", 1)[-1].rstrip("/")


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
        # The body carries the instructions now, so the attachment is a copy to
        # keep rather than the thing that explains anything.
        sentences.append("A printable copy is attached.")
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
    """The notice sent after a live create, to the personal address on file.

    Shares its layout with the on-demand handout — see `sso_document_html`.
    Two things stay particular to this one, and both are load-bearing:

    * it says **where it was sent and why**, because the SIS address is not one
      Warden can verify belongs to the student. A parent or a school
      administrator who opens one needs to know what it is without reading the
      attachment;
    * it promises a change-password prompt only when `import.force_password_change`
      actually wrote `pwdLastSet=0`. Claiming a prompt that never appears sends
      the reader looking for a screen that does not exist.
    """
    state = PASSWORD_NEW_FORCED if force_password_change else PASSWORD_NEW
    shared = {
        "sam_account_name": sam_account_name,
        "campus_email": campus_email,
        "help_desk": help_desk,
        "password_state": state,
        "personal_address": True,
        "display_name": display_name,
        "has_attachment": bool(attachments),
    }
    return NotificationMessage(
        to_address=to_address,
        from_address=from_address,
        reply_to=reply_to,
        subject=subject,
        body_text=sso_document_text(**shared),
        body_html=sso_document_html(**shared),
        attachments=_attachments_with_logo(attachments),
    )

#: CID for the institutional lockup inline attachment. Matches `src="cid:…"` in
#: the masthead and the same asset the SSO PDF draws on its green band.
LOGO_CONTENT_ID = "mvsu-logo"


def logo_inline_attachment() -> Attachment | None:
    """The MVSU lockup as a Graph inline image, or nothing when the asset is missing."""
    if not logo_available():
        return None
    try:
        content = LOGO_PATH.read_bytes()
    except OSError:
        return None
    return Attachment(
        filename="mvsu-logo.png",
        content_bytes=content,
        media_type="image/png",
        content_id=LOGO_CONTENT_ID,
        is_inline=True,
    )


def _attachments_with_logo(attachments: tuple[Attachment, ...]) -> tuple[Attachment, ...]:
    logo = logo_inline_attachment()
    if logo is None:
        return attachments
    return (logo,) + attachments

#: Dark-mode overrides, in a `<style>` block because inline styles cannot carry
#: a media query. `!important` is required: an inline style beats a stylesheet
#: rule, and every colour below is overriding one.
#:
#: Without the `color-scheme` declarations in the head, iOS Mail invents its own
#: inversion — it darkens the card but leaves the brand green untouched, and the
#: result is muddy. Declaring support and shipping explicit rules is what keeps
#: the palette ours in both appearances.
_SSO_DARK_STYLES = """
@media (prefers-color-scheme: dark) {
  .m-body { background: #0F1512 !important; }
  .m-card { background: #161D19 !important; }
  .m-ink { color: #E6EDE8 !important; }
  .m-soft { color: #AEBDB4 !important; }
  .m-panel { background: #1C2721 !important; border-color: #2E3C34 !important; }
  .m-hair { border-color: #2E3C34 !important; }
  .m-link { color: #7FD0A2 !important; }
  .m-mono { color: #E6EDE8 !important; }
  .m-label { color: #9FB2A7 !important; }
}
"""

_MONO_STACK = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
_SANS_STACK = "-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"


def _label(text: str) -> str:
    return (
        '<p class="m-label" style="margin:0 0 5px; font-size:12px; font-weight:700; '
        f'letter-spacing:.1em; text-transform:uppercase; color:#6A796F;">{html.escape(text)}</p>'
    )


def _value(text: str, *, bottom: int = 16) -> str:
    """A credential, at a size worth reading, that wraps somewhere sensible.

    `word-break: break-all` splits at whatever character the edge lands on —
    "…@mvsu.ed / u" — and it wins over any seam you offer, because it breaks
    greedily rather than looking for a better opportunity first. `overflow-wrap:
    anywhere` takes the `<wbr>` after the @ when there is one and only breaks
    mid-token when nothing else fits. `word-wrap` is the legacy alias, for
    clients that predate the modern property.
    """
    escaped = html.escape(text).replace("@", "@<wbr>")
    return (
        f'<p class="m-mono" style="margin:0 0 {bottom}px; font-size:20px; line-height:1.35; '
        f'font-family:{_MONO_STACK}; color:#132F1F; overflow-wrap:anywhere; '
        f'word-wrap:break-word;">{escaped}</p>'
    )


def _cell(inner: str, *, padding: str) -> str:
    return f'<tr><td style="padding:{padding};">{inner}</td></tr>'


def _masthead_inner() -> str:
    """Green-band header: institutional lockup when the asset exists, else text."""
    if logo_available():
        oit = (
            '<p style="margin:0; font-size:10.5px; font-weight:600; line-height:1.4; '
            'letter-spacing:.13em; color:#C8E3D3; text-transform:uppercase;">'
            "Office of Information Technology</p>"
        )
        return (
            '<table role="presentation" cellpadding="0" cellspacing="0" border="0">'
            "<tr>"
            '<td style="vertical-align:middle;">'
            f'<img src="cid:{LOGO_CONTENT_ID}" alt="Mississippi Valley State University" '
            'width="181" height="40" style="display:block;border:0;" />'
            "</td>"
            '<td style="width:16px; font-size:0; line-height:0;">&nbsp;</td>'
            '<td width="1" style="width:1px; background:#FFFFFF; font-size:0; line-height:0;">'
            "&nbsp;</td>"
            '<td style="width:16px; font-size:0; line-height:0;">&nbsp;</td>'
            f'<td style="vertical-align:middle;">{oit}</td>'
            "</tr></table>"
        )
    return (
        '<p style="margin:0 0 5px; font-family:Georgia,\'Times New Roman\',serif; font-size:24px; '
        'line-height:1.1; color:#FFFFFF; letter-spacing:.01em;">MVSU</p>'
        '<p style="margin:0; font-size:10.5px; font-weight:600; line-height:1.4; '
        'letter-spacing:.13em; color:#C8E3D3; text-transform:uppercase;">'
        "Office of Information Technology</p>"
    )


#: Non-breaking hyphen. "Wi-Fi" wrapping mid-token on a narrow screen is the
#: sort of thing that reads as broken rather than tight.
NBHY = "&#8209;"


def sso_document_html(
    *,
    sam_account_name: str,
    campus_email: str,
    help_desk: str,
    password_reset_url: str = DEFAULT_PASSWORD_RESET_URL,
    password_state: str = PASSWORD_UNCHANGED,
    personal_address: bool = False,
    display_name: str = "",
    has_attachment: bool = False,
    note: str = "",
) -> str:
    """The handout as an email body, laid out for a phone.

    **Every message Warden sends about an account uses this.** The create-time
    notice and the on-demand handout differ in two paragraphs — the opener and
    the password block — and nothing else; when they were two layouts, only one
    of them was legible on a phone.

    Single column, 600px maximum, 17px base, tables and inline styles only —
    no flexbox, no grid, no external stylesheet, because Outlook renders with
    the Word engine and several clients strip anything they cannot inline.

    The order is deliberate and differs from the PDF's. The document opens by
    explaining what an SSO account is; this opens with the two strings the
    reader has to type, because on a phone the top of the message is most of
    the message. Everything else is reference material they will read once.

    `personal_address` marks the one case where the recipient may not be the
    account holder: the create-time notice goes to whatever address the SIS had,
    and Warden cannot verify it belongs to the student. A parent or a school
    administrator who opens one has to be able to tell what it is, so that
    message says where it was sent and why.
    """
    sam = html.escape(sam_account_name)
    desk = html.escape(help_desk)

    masthead = _cell(
        _masthead_inner(),
        padding="20px 22px 18px",
    ).replace('<td style="', '<td style="background:#006F3C; ')

    if personal_address:
        greeting = f"Hello {html.escape(display_name)} &mdash; " if display_name else ""
        lead = (
            f"{greeting}Mississippi Valley State University has created your account. "
            "You are receiving this at the personal address the university has on file."
        )
    else:
        lead = (
            f"One account for email, campus Wi{NBHY}Fi, university computers, and MVSU "
            "online services. Here is what to sign in with."
        )

    intro = _cell(
        '<h1 class="m-ink" style="margin:0 0 10px; font-size:25px; line-height:1.25; '
        'font-weight:600; color:#132F1F;">Your MVSU SSO account</h1>'
        '<p class="m-soft" style="margin:0; font-size:17px; line-height:1.55; color:#3A3C36;">'
        f"{lead}</p>",
        padding="28px 22px 0",
    )

    credentials = _cell(
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'class="m-panel" style="background:#E9F2EC; border:1px solid #CFE0D5; border-radius:10px;">'
        '<tr><td style="padding:18px 18px 16px;">'
        + _label("Email address")
        + _value(campus_email)
        + _label("Username")
        + _value(sam_account_name, bottom=6)
        + '<p class="m-soft" style="margin:0; font-size:15px; line-height:1.5; color:#6A796F;">'
        f"Just the part before the @ sign. Use this one for Wi{NBHY}Fi and lab computers.</p>"
        "</td></tr></table>",
        padding="22px 22px 0",
    )

    if password_state in (PASSWORD_NEW, PASSWORD_NEW_FORCED):
        # The formula, never solved for this recipient. Working it out here
        # would put their actual password in an inbox — the one thing every
        # path in Warden refuses to do — so the example stays John Smith's,
        # exactly as the PDF prints it.
        hint = password_formula_hint()
        # Not str.capitalize(): it lowercases everything after the first letter,
        # which turns "your University ID" into "your university id".
        formula = html.escape(hint[:1].upper() + hint[1:])
        next_steps = " ".join(
            next_steps_sentences(
                force_password_change=password_state == PASSWORD_NEW_FORCED,
                has_attachment=has_attachment,
            )
        )
        password = _cell(
            _label("Temporary password")
            + '<p class="m-ink" style="margin:0 0 8px; font-size:17px; line-height:1.5; '
            f'font-weight:600; color:#132F1F;">{formula}.</p>'
            '<p class="m-soft" style="margin:0 0 12px; font-size:15px; line-height:1.5; '
            'color:#3A3C36;">For example, John Smith with University ID '
            f'<span style="font-family:{_MONO_STACK};">V00140346</span> would type '
            f'<span style="font-family:{_MONO_STACK};">V00140346@JS</span>.</p>'
            '<p class="m-soft" style="margin:0; font-size:15px; line-height:1.5; color:#3A3C36;">'
            f"{html.escape(next_steps)}</p>",
            padding="18px 22px 0",
        )
    else:
        attached = (
            " A printable copy of these instructions is attached." if has_attachment else ""
        )
        # The reset link is the one place in this message where a recipient is
        # asked to act, so it is a link rather than a URL to retype — the whole
        # point of self-service is lost if the first step is transcription.
        if password_reset_url:
            label = html.escape(_reset_label(password_reset_url))
            action = (
                "Forgotten it? Reset it yourself at "
                f'<a class="m-link" href="{html.escape(password_reset_url, quote=True)}" '
                f'style="color:#006F3C; font-weight:600;">{label}</a>. '
                "You will be asked to confirm your identity using the phone number or "
                "alternate email in your security info. If you have not set that up, or "
                f'it is out of date, email <a class="m-link" href="mailto:{desk}" '
                f'style="color:#006F3C; font-weight:600;">{desk}</a>.'
            )
        else:
            action = (
                f'If you cannot remember it, email <a class="m-link" href="mailto:{desk}" '
                f'style="color:#006F3C; font-weight:600;">{desk}</a> and we will reset it.'
            )
        password = _cell(
            _label("Password")
            + '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.5; '
            'color:#3A3C36;">Unchanged &mdash; keep using the password you already have. '
            f"{action}{attached}</p>",
            padding="18px 22px 0",
        )

    note_row = (
        _cell(
            '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.55; '
            f'color:#3A3C36;">{html.escape(note)}</p>',
            padding="18px 22px 0",
        )
        if note
        else ""
    )

    mail_section = _cell(
        '<hr class="m-hair" style="border:0; border-top:1px solid #EBE9E3; margin:0 0 18px;">'
        '<h2 class="m-ink" style="margin:0 0 8px; font-size:17px; line-height:1.4; '
        'font-weight:600; color:#132F1F;">Reading your email</h2>'
        '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.55; color:#3A3C36;">'
        'Go to <a class="m-link" href="https://outlook.office.com" '
        'style="color:#006F3C; font-weight:600;">outlook.office.com</a> and sign in with your '
        "full MVSU email address.</p>",
        padding="22px 22px 0",
    )

    wifi_section = _cell(
        '<h2 class="m-ink" style="margin:0 0 8px; font-size:17px; line-height:1.4; '
        f'font-weight:600; color:#132F1F;">Campus Wi{NBHY}Fi and university computers</h2>'
        '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.55; color:#3A3C36;">'
        f'Sign in with your username &mdash; <span class="m-mono" style="font-family:{_MONO_STACK}; '
        f'color:#132F1F;">{sam}</span> &mdash; and your password. Not your full email address.</p>',
        padding="20px 22px 0",
    )

    help_section = _cell(
        '<hr class="m-hair" style="border:0; border-top:1px solid #EBE9E3; margin:0 0 18px;">'
        '<h2 class="m-ink" style="margin:0 0 10px; font-size:17px; line-height:1.4; '
        'font-weight:600; color:#132F1F;">If you cannot sign in</h2>'
        '<p class="m-soft" style="margin:0 0 12px; font-size:16px; line-height:1.55; '
        f'color:#3A3C36;">Email <a class="m-link" href="mailto:{desk}" '
        f'style="color:#006F3C; font-weight:600;">{desk}</a>'
        ", Monday to Friday, 8:00&nbsp;a.m. to 5:00&nbsp;p.m. Most requests get a reply within "
        "two to four hours.</p>"
        '<p class="m-soft" style="margin:0 0 6px; font-size:15px; line-height:1.5; '
        'color:#6A796F;">Please include:</p>'
        '<p class="m-soft" style="margin:0; font-size:15px; line-height:1.7; color:#3A3C36;">'
        "Your full name<br>Your University ID<br>A phone number we can reach you on<br>"
        "What happens when you try to sign in</p>",
        padding="22px 22px 0",
    )

    security_note = _cell(
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'class="m-panel" style="background:#E9F2EC; border-left:3px solid #006F3C; '
        'border-radius:0 8px 8px 0;"><tr><td style="padding:14px 16px;">'
        '<p class="m-ink" style="margin:0 0 4px; font-size:15px; font-weight:600; '
        'color:#132F1F;">Never share your password</p>'
        '<p class="m-soft" style="margin:0; font-size:15px; line-height:1.5; color:#3A3C36;">'
        "MVSU staff will never ask for it. Do not put it in an email, a text message, or a "
        "support request.</p></td></tr></table>",
        padding="22px 22px 0",
    )

    footer = _cell(
        '<hr class="m-hair" style="border:0; border-top:1px solid #EBE9E3; margin:0 0 14px;">'
        '<p class="m-soft" style="margin:0; font-size:13px; line-height:1.55; color:#6A796F;">'
        "Mississippi Valley State University &middot; Office of Information Technology<br>"
        "You are receiving this because an MVSU account was issued to you. If you were not "
        "expecting this message, please contact the Help Desk.</p>",
        padding="24px 22px 28px",
    )

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        '<meta name="supported-color-schemes" content="light dark">'
        "<title>Your MVSU SSO account</title>"
        f"<style>{_SSO_DARK_STYLES}</style></head>"
        '<body class="m-body" style="margin:0; padding:0; background:#F1F4F1; '
        '-webkit-text-size-adjust:100%;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'class="m-body" style="background:#F1F4F1;"><tr><td align="center" style="padding:0;">'
        '<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" '
        'class="m-card" style="width:100%; max-width:600px; background:#FFFFFF; '
        f'font-family:{_SANS_STACK};">'
        + masthead
        + intro
        + credentials
        + password
        + note_row
        + mail_section
        + wifi_section
        + help_section
        + security_note
        + footer
        + "</table></td></tr></table></body></html>"
    )


def sso_document_text(
    *,
    sam_account_name: str,
    campus_email: str,
    help_desk: str,
    password_reset_url: str = DEFAULT_PASSWORD_RESET_URL,
    password_state: str = PASSWORD_UNCHANGED,
    personal_address: bool = False,
    display_name: str = "",
    has_attachment: bool = False,
    note: str = "",
) -> str:
    """The same handout as plain text.

    Not an afterthought: it is what a client that strips HTML shows, and it is
    already the most readable thing Warden sends on a small screen. Same order
    as the HTML — credentials first — and short lines, since a phone wraps
    plain text at whatever width it likes.
    """
    if personal_address:
        opening = [
            f"Hello {display_name}," if display_name else "Hello,",
            "",
            "Mississippi Valley State University has created your account. You",
            "are receiving this at the personal address the university has on file.",
        ]
    else:
        opening = [
            "One account for email, campus Wi-Fi, university computers, and",
            "MVSU online services.",
        ]

    lines = ["YOUR MVSU SSO ACCOUNT", "", *opening, "",
             f"Email address: {campus_email}",
             f"Username: {sam_account_name}",
             "  (just the part before the @ sign — use it for Wi-Fi and lab computers)",
             ""]

    if password_state in (PASSWORD_NEW, PASSWORD_NEW_FORCED):
        next_steps = next_steps_sentences(
            force_password_change=password_state == PASSWORD_NEW_FORCED,
            has_attachment=has_attachment,
        )
        lines += [
            f"Temporary password: {password_formula_hint()}.",
            "  For example, John Smith with University ID V00140346 would type",
            "  V00140346@JS.",
            *[f"  {sentence}" for sentence in next_steps],
            "",
        ]
    else:
        # Wrapped rather than written short: these sentences carry a URL and a
        # mailbox from config, so their length is not knowable here the way the
        # hand-set lines above are.
        reset = textwrap.wrap(
            " ".join(password_reset_sentences(password_reset_url, help_desk)),
            width=72,
            initial_indent="  ",
            subsequent_indent="  ",
            break_long_words=False,
            break_on_hyphens=False,
        )
        lines += [
            "Password: unchanged — keep using the one you already have.",
            *reset,
            *(["  A printable copy of these instructions is attached."] if has_attachment else []),
            "",
        ]

    if note:
        lines += [note, ""]

    lines += [
        "READING YOUR EMAIL",
        "Go to outlook.office.com and sign in with your full MVSU email address.",
        "",
        "CAMPUS WI-FI AND UNIVERSITY COMPUTERS",
        f"Sign in with your username — {sam_account_name} — and your password,",
        "not your full email address.",
        "",
        "IF YOU CANNOT SIGN IN",
        f"Email {help_desk}, Monday to Friday,",
        "8:00 a.m. to 5:00 p.m. Please include your full name, your University",
        "ID, a phone number, and what happens when you try to sign in.",
        "",
        "NEVER SHARE YOUR PASSWORD",
        "MVSU staff will never ask for it. Do not put it in an email, a text",
        "message, or a support request.",
        "",
        "Mississippi Valley State University · Office of Information Technology",
        "You are receiving this because an MVSU account was issued to you. If",
        "you were not expecting this message, please contact the Help Desk.",
    ]
    return "\n".join(lines)


def compose_sso_document(
    *,
    display_name: str = "",
    sam_account_name: str,
    campus_email: str,
    to_address: str,
    from_address: str,
    reply_to: str,
    subject: str,
    help_desk: str,
    password_reset_url: str = DEFAULT_PASSWORD_RESET_URL,
    new_account: bool = False,
    note: str = "",
    attachments: tuple[Attachment, ...] = (),
) -> NotificationMessage:
    """Build the on-demand SSO handout mail.

    Same layout as the create-time notice, minus its two particulars: this one
    is addressed by an operator rather than sent to whatever the SIS had, so it
    does not explain where it was sent, and it makes no claim about a
    change-password prompt it has no way to know about.

    `new_account` restores the create wording for a genuine resend — an account
    made minutes ago. Left off, the message says the existing password is
    unchanged, which is the only thing Warden can honestly say about one.

    `display_name` is accepted and unused: the body opens with the two strings
    the reader has to type, and the footer's "an MVSU account was issued to you"
    does the work a greeting would have done for an unexpected recipient.
    """
    shared = {
        "sam_account_name": sam_account_name,
        "campus_email": campus_email,
        "help_desk": help_desk,
        "password_reset_url": password_reset_url,
        "password_state": PASSWORD_NEW if new_account else PASSWORD_UNCHANGED,
        "personal_address": False,
        "has_attachment": bool(attachments),
        "note": note,
    }
    return NotificationMessage(
        to_address=to_address,
        from_address=from_address,
        reply_to=reply_to,
        subject=subject,
        body_text=sso_document_text(**shared),
        body_html=sso_document_html(**shared),
        attachments=_attachments_with_logo(attachments),
    )


# ---------------------------------------------------------------------------
# Advance notice of the @students.mvsu.edu switch
# ---------------------------------------------------------------------------

DEFAULT_PILOT_NOTICE_SUBJECT = "Your MVSU student email address is changing"


def _when_phrase(effective_date: str) -> str:
    effective_date = str(effective_date or "").strip()
    return f"On {effective_date}" if effective_date else "Soon"


def pilot_migration_notice_html(
    *,
    current_email: str,
    new_email: str,
    new_username: str,
    help_desk: str,
    effective_date: str = "",
    note: str = "",
) -> str:
    """The advance notice, in the handout's layout (one column, phone first).

    It goes to the address the student reads *today* — the old one — and names
    the two strings they will type after the switch. It promises nothing about
    the password beyond "unchanged", which is true of a migration.
    """
    desk = html.escape(help_desk)
    when = html.escape(_when_phrase(effective_date))

    masthead = _cell(
        _masthead_inner(),
        padding="20px 22px 18px",
    ).replace('<td style="', '<td style="background:#006F3C; ')

    intro = _cell(
        '<h1 class="m-ink" style="margin:0 0 10px; font-size:25px; line-height:1.25; '
        'font-weight:600; color:#132F1F;">Your student email address is changing</h1>'
        '<p class="m-soft" style="margin:0; font-size:17px; line-height:1.55; color:#3A3C36;">'
        "MVSU is moving every student account to its own address ending in "
        f"@students.mvsu.edu. {when}, your account changes to:</p>",
        padding="28px 22px 0",
    )

    credentials = _cell(
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'class="m-panel" style="background:#E9F2EC; border:1px solid #CFE0D5; border-radius:10px;">'
        '<tr><td style="padding:18px 18px 16px;">'
        + _label("New email address")
        + _value(new_email)
        + _label("New username")
        + _value(new_username, bottom=6)
        + '<p class="m-soft" style="margin:0 0 14px; font-size:15px; line-height:1.5; color:#6A796F;">'
        f"Use this for Wi{NBHY}Fi and lab computers after the switch.</p>"
        + _label("Current email address")
        + '<p class="m-soft" style="margin:0; font-size:15px; line-height:1.5; color:#3A3C36;">'
        f"{html.escape(current_email)} &mdash; keep using it until the switch.</p>"
        "</td></tr></table>",
        padding="22px 22px 0",
    )

    same = _cell(
        '<h2 class="m-ink" style="margin:0 0 8px; font-size:17px; line-height:1.4; '
        'font-weight:600; color:#132F1F;">What stays the same</h2>'
        '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.7; color:#3A3C36;">'
        "Your password does not change.<br>"
        "Mail sent to your current address keeps reaching you.<br>"
        "Your mailbox, OneDrive files and Teams chats move with you.</p>",
        padding="22px 22px 0",
    )

    todo = _cell(
        '<h2 class="m-ink" style="margin:0 0 8px; font-size:17px; line-height:1.4; '
        'font-weight:600; color:#132F1F;">What to do</h2>'
        '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.55; color:#3A3C36;">'
        "Nothing yet. After the switch, sign in everywhere with your new email address, and use "
        "your new username on campus computers and Wi"
        f"{NBHY}Fi. Your phone and laptop may ask you to sign in again once. Update any "
        "outside accounts, such as scholarship or job sites, that use your current address.</p>",
        padding="18px 22px 0",
    )

    note_row = (
        _cell(
            '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.55; '
            f'color:#3A3C36;">{html.escape(note)}</p>',
            padding="18px 22px 0",
        )
        if note
        else ""
    )

    help_section = _cell(
        '<hr class="m-hair" style="border:0; border-top:1px solid #EBE9E3; margin:0 0 18px;">'
        '<h2 class="m-ink" style="margin:0 0 8px; font-size:17px; line-height:1.4; '
        'font-weight:600; color:#132F1F;">Questions?</h2>'
        '<p class="m-soft" style="margin:0; font-size:16px; line-height:1.55; color:#3A3C36;">'
        f'Email <a class="m-link" href="mailto:{desk}" style="color:#006F3C; font-weight:600;">'
        f"{desk}</a>, Monday to Friday, 8:00&nbsp;a.m. to 5:00&nbsp;p.m.</p>",
        padding="22px 22px 0",
    )

    footer = _cell(
        '<hr class="m-hair" style="border:0; border-top:1px solid #EBE9E3; margin:0 0 14px;">'
        '<p class="m-soft" style="margin:0; font-size:13px; line-height:1.55; color:#6A796F;">'
        "Mississippi Valley State University &middot; Office of Information Technology<br>"
        "You are receiving this because you have an MVSU student account. MVSU staff will "
        "never ask for your password.</p>",
        padding="24px 22px 28px",
    )

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        '<meta name="supported-color-schemes" content="light dark">'
        "<title>Your student email address is changing</title>"
        f"<style>{_SSO_DARK_STYLES}</style></head>"
        '<body class="m-body" style="margin:0; padding:0; background:#F1F4F1; '
        '-webkit-text-size-adjust:100%;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'class="m-body" style="background:#F1F4F1;"><tr><td align="center" style="padding:0;">'
        '<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" '
        'class="m-card" style="width:100%; max-width:600px; background:#FFFFFF; '
        f'font-family:{_SANS_STACK};">'
        + masthead
        + intro
        + credentials
        + same
        + todo
        + note_row
        + help_section
        + footer
        + "</table></td></tr></table></body></html>"
    )


def pilot_migration_notice_text(
    *,
    current_email: str,
    new_email: str,
    new_username: str,
    help_desk: str,
    effective_date: str = "",
    note: str = "",
) -> str:
    lines = [
        "YOUR STUDENT EMAIL ADDRESS IS CHANGING",
        "",
        "MVSU is moving every student account to its own address ending in",
        f"@students.mvsu.edu. {_when_phrase(effective_date)}, your account changes to:",
        "",
        f"New email address: {new_email}",
        f"New username:      {new_username}  (for Wi-Fi and lab computers)",
        f"Current address:   {current_email}  (keep using it until the switch)",
        "",
        "WHAT STAYS THE SAME",
        "- Your password does not change.",
        "- Mail sent to your current address keeps reaching you.",
        "- Your mailbox, OneDrive files and Teams chats move with you.",
        "",
        "WHAT TO DO",
        "Nothing yet. After the switch, sign in everywhere with your new email",
        "address, and use your new username on campus computers and Wi-Fi. Your",
        "phone and laptop may ask you to sign in again once. Update any outside",
        "accounts, such as scholarship or job sites, that use your current address.",
        "",
    ]
    if note:
        lines += [note, ""]
    lines += [
        "QUESTIONS?",
        f"Email {help_desk}, Monday to Friday, 8:00 a.m. to 5:00 p.m.",
        "",
        "Mississippi Valley State University · Office of Information Technology",
        "You are receiving this because you have an MVSU student account.",
        "MVSU staff will never ask for your password.",
    ]
    return "\n".join(lines)


def compose_pilot_migration_notice(
    *,
    current_email: str,
    new_email: str,
    new_username: str,
    to_address: str,
    from_address: str,
    reply_to: str,
    subject: str = DEFAULT_PILOT_NOTICE_SUBJECT,
    help_desk: str,
    effective_date: str = "",
    note: str = "",
) -> NotificationMessage:
    shared = {
        "current_email": current_email,
        "new_email": new_email,
        "new_username": new_username,
        "help_desk": help_desk,
        "effective_date": effective_date,
        "note": note,
    }
    return NotificationMessage(
        to_address=to_address,
        from_address=from_address,
        reply_to=reply_to,
        subject=subject,
        body_text=pilot_migration_notice_text(**shared),
        body_html=pilot_migration_notice_html(**shared),
        attachments=_attachments_with_logo(()),
    )
