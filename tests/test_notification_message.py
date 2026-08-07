"""Message composition and the Graph sendMail payload shape."""

from __future__ import annotations

import base64

from app.notifications.message import Attachment, compose, compose_sso_document


def build(**overrides):
    kwargs = {
        "display_name": "Adelyn Kirkland",
        "sam_account_name": "adelyn.kirkland",
        "campus_email": "adelyn.kirkland@mvsu.edu",
        "to_address": "adelynkirkland13@example.com",
        "from_address": "helpdesk@mvsu.edu",
        "reply_to": "helpdesk@mvsu.edu",
        "subject": "Your MVSU account is ready",
        "help_desk": "helpdesk@mvsu.edu",
    }
    kwargs.update(overrides)
    return compose(**kwargs)


def test_body_carries_identity_but_only_a_password_formula():
    message = build()
    assert "adelyn.kirkland" in message.body_text
    assert "adelyn.kirkland@mvsu.edu" in message.body_text
    # "University ID" is what the PDF calls it, and the same body now goes to
    # staff, whose extensionAttribute3 holds an employee ID.
    assert "your University ID" in message.body_text


def test_body_explains_itself_to_an_unintended_recipient():
    """Warden cannot verify the address belongs to the student, so a parent or
    school administrator who gets one must be able to tell what it is."""
    message = build()
    assert "Mississippi Valley State University" in message.body_text
    assert "were not expecting this message" in message.body_text
    assert "helpdesk@mvsu.edu" in message.body_text


def test_graph_payload_shape():
    message = build()
    payload = message.to_graph_payload()
    graph_message = payload["message"]
    assert graph_message["subject"] == "Your MVSU account is ready"
    assert graph_message["toRecipients"] == [
        {"emailAddress": {"address": "adelynkirkland13@example.com"}}
    ]
    assert graph_message["replyTo"] == [{"emailAddress": {"address": "helpdesk@mvsu.edu"}}]
    assert graph_message["body"]["contentType"] == "HTML"


def test_attachment_is_base64_encoded_for_graph():
    message = build(attachments=(Attachment(filename="doc.pdf", content_bytes=b"%PDF-1.4 x"),))
    attachments = message.to_graph_payload()["message"]["attachments"]
    pdf = next(item for item in attachments if item["name"] == "doc.pdf")
    assert pdf["@odata.type"] == "#microsoft.graph.fileAttachment"
    assert pdf["contentType"] == "application/pdf"
    assert base64.b64decode(pdf["contentBytes"]) == b"%PDF-1.4 x"


def test_inline_logo_is_base64_encoded_for_graph():
    message = build()
    attachments = message.to_graph_payload()["message"]["attachments"]
    logo = next(item for item in attachments if item.get("contentId") == "mvsu-logo")
    assert logo["name"] == "mvsu-logo.png"
    assert logo["contentType"] == "image/png"
    assert logo["isInline"] is True
    assert logo["contentBytes"]


def test_masthead_embeds_the_institutional_lockup():
    html_body = build().body_html
    assert 'src="cid:mvsu-logo"' in html_body
    assert "Mississippi Valley State University" in html_body


def test_no_file_attachments_key_when_only_the_inline_logo_is_present():
    graph_message = build().to_graph_payload()["message"]
    attachments = graph_message["attachments"]
    assert len(attachments) == 1
    assert attachments[0]["isInline"] is True


def test_change_password_prompt_is_promised_only_when_the_import_forces_it():
    """import.force_password_change is what sets pwdLastSet=0. Without it there
    is no prompt, so the mail must not claim there will be one."""
    forced = build(force_password_change=True)
    assert "You will be asked to change the temporary password" in forced.body_text
    assert "You will be asked to change the temporary password" in forced.body_html

    not_forced = build(force_password_change=False)
    assert "You will be asked to change" not in not_forced.body_text
    assert "You will be asked to change" not in not_forced.body_html
    assert "please change the temporary password after you sign in" in not_forced.body_text


def test_force_password_change_defaults_to_no_promise():
    """The config default is false, so the default message must not promise it."""
    assert "You will be asked to change" not in build().body_text


def test_an_attachment_is_mentioned_only_when_something_is_attached():
    """The body carries the instructions now, so the PDF is a copy to keep —
    not, as the wording used to have it, the guide that explains anything."""
    with_pdf = build(attachments=(Attachment(filename="doc.pdf", content_bytes=b"%PDF"),))
    assert "A printable copy is attached" in with_pdf.body_text
    assert "A printable copy is attached" in with_pdf.body_html

    without_pdf = build()
    assert "attached" not in without_pdf.body_text
    assert "attached" not in without_pdf.body_html


def test_next_steps_paragraph_is_dropped_entirely_when_nothing_applies():
    """Neither claim holds: no prompt promised, no attachment referenced."""
    message = build(force_password_change=False)
    assert "printable copy" not in message.body_text
    assert "You will be asked" not in message.body_text
    # The security nudge still stands on its own.
    assert "please change the temporary password" in message.body_text


def test_display_name_is_html_escaped():
    message = build(display_name="Mary <script>alert(1)</script> Jones")
    assert "<script>" not in message.body_html
    assert "&lt;script&gt;" in message.body_html


def test_missing_display_name_degrades_to_a_plain_greeting():
    message = build(display_name="")
    assert "Hello," in message.body_text
    assert "Hello ," not in message.body_text


# ---------------------------------------------------------------------------
# On-demand SSO handout — the message body *is* the document
# ---------------------------------------------------------------------------


def handout(**overrides):
    kwargs = {
        "sam_account_name": "maya.robinson",
        "campus_email": "maya.robinson@mvsu.edu",
        "to_address": "maya.robinson@mvsu.edu",
        "from_address": "helpdesk@mvsu.edu",
        "reply_to": "helpdesk@mvsu.edu",
        "subject": "Your MVSU SSO account",
        "help_desk": "helpdesk@mvsu.edu",
    }
    kwargs.update(overrides)
    return compose_sso_document(**kwargs)


def test_both_parts_carry_the_credentials():
    """The plain-text part is what a client that strips HTML shows."""
    message = handout()
    # <wbr> marks where a long address may wrap; it is markup, not content, so
    # the assertion is about what the reader sees rather than the source.
    for body in (message.body_text, message.body_html.replace("<wbr>", "")):
        assert "maya.robinson" in body
        assert "maya.robinson@mvsu.edu" in body


def test_a_reissue_never_mentions_a_password():
    message = handout()
    assert "Temporary password" not in message.body_html
    assert "Temporary password" not in message.body_text
    assert "Unchanged" in message.body_html


def test_a_new_account_gets_the_formula_and_never_the_password():
    """Solving the formula for this recipient would put their password in an inbox."""
    message = handout(new_account=True, sam_account_name="john.smith")
    assert "then your initials in capitals" in message.body_html
    # The worked example is John Smith's, exactly as the PDF prints it — a
    # generic illustration, not this account's credentials.
    assert "V00140346@JS" in message.body_html
    assert "V00140346@JS" in message.body_text


def test_the_body_is_laid_out_for_a_phone():
    html_body = handout().body_html
    # Single column at a readable base size, capped at a width a phone can show.
    assert "max-width:600px" in html_body
    assert "font-size:17px" in html_body
    assert 'name="viewport"' in html_body
    # Anything a mail client would drop on the floor.
    assert "display:flex" not in html_body
    assert "display:grid" not in html_body
    assert "<link" not in html_body


def test_dark_mode_is_declared_rather_than_left_to_the_client():
    """Undeclared, iOS Mail invents an inversion that leaves the brand green muddy."""
    html_body = handout().body_html
    assert 'name="color-scheme"' in html_body
    assert "@media (prefers-color-scheme: dark)" in html_body


def test_the_help_desk_email_is_linked_in_the_message():
    html_body = handout().body_html
    assert 'href="mailto:helpdesk@mvsu.edu"' in html_body
    assert ">helpdesk@mvsu.edu</a>" in html_body
    assert "{desk}" not in html_body
    assert "helpdesk@mvsu.edu" in handout().body_text
    assert "tel:" not in html_body


def test_the_handout_explains_itself_to_an_unintended_recipient():
    message = handout()
    for body in (message.body_text, message.body_html):
        assert "Mississippi Valley State University" in body
        assert "were not expecting this message" in body


def test_a_note_reaches_both_parts():
    message = handout(note="Your account was migrated on 4 August.")
    assert "migrated on 4 August" in message.body_text
    assert "migrated on 4 August" in message.body_html


def test_values_are_escaped_into_the_html():
    message = handout(sam_account_name="a&b", campus_email="a&b@mvsu.edu")
    assert "a&amp;b" in message.body_html
    assert "a&b@mvsu.edu" not in message.body_html


# ---------------------------------------------------------------------------
# One layout for every message Warden sends about an account
# ---------------------------------------------------------------------------


def test_the_create_notice_uses_the_phone_layout_too():
    """It used to be a 15px cover note pointing at the attachment."""
    html_body = build().body_html
    assert "max-width:600px" in html_body
    assert "font-size:17px" in html_body
    assert "@media (prefers-color-scheme: dark)" in html_body
    assert 'href="mailto:helpdesk@mvsu.edu"' in html_body
    assert "tel:" not in html_body


def test_both_messages_share_a_body_but_for_their_two_particulars():
    notice = build()
    handout = compose_sso_document(
        sam_account_name="adelyn.kirkland",
        campus_email="adelyn.kirkland@mvsu.edu",
        to_address="adelyn.kirkland@mvsu.edu",
        from_address="helpdesk@mvsu.edu",
        reply_to="helpdesk@mvsu.edu",
        subject="Your MVSU SSO account",
        help_desk="helpdesk@mvsu.edu",
    )
    # Everything that is reference material is identical.
    for shared in (
        "Reading your email",
        "Campus Wi",
        "If you cannot sign in",
        "Never share your password",
    ):
        assert shared in notice.body_html
        assert shared in handout.body_html

    # The notice says where it was sent and why; the handout was addressed by
    # an operator and has nothing to explain.
    assert "personal address the university has on file" in notice.body_html
    assert "personal address" not in handout.body_html


def test_only_the_create_notice_claims_a_password_prompt():
    """The handout has no way to know whether pwdLastSet was zeroed."""
    forced = build(force_password_change=True)
    assert "You will be asked to change" in forced.body_text

    resend = compose_sso_document(
        sam_account_name="adelyn.kirkland",
        campus_email="adelyn.kirkland@mvsu.edu",
        to_address="adelyn.kirkland@mvsu.edu",
        from_address="helpdesk@mvsu.edu",
        reply_to="helpdesk@mvsu.edu",
        subject="Your MVSU SSO account",
        help_desk="helpdesk@mvsu.edu",
        new_account=True,
    )
    assert "You will be asked to change" not in resend.body_text


def test_a_long_address_wraps_at_the_at_sign():
    """Left to break-all it split mid-TLD — "…@mvsu.ed / u"."""
    message = build(campus_email="adelyn.kirkland@mvsu.edu")
    assert "adelyn.kirkland@<wbr>mvsu.edu" in message.body_html
    assert "word-break:break-all" not in message.body_html


def test_the_formula_keeps_its_capitals():
    """str.capitalize() would render it "your university id"."""
    assert "Your University ID" in build().body_html


# ---------------------------------------------------------------------------
# A password Warden did not set: self-service reset, Help Desk as the fallback
# ---------------------------------------------------------------------------


def test_a_forgotten_password_is_self_service_rather_than_a_help_desk_errand():
    """The old copy offered exactly one route — email us — for a task the tenant
    already lets people do themselves."""
    message = handout()
    for body in (message.body_text, message.body_html):
        assert "passwordreset.microsoftonline.com" in body
        assert "Reset it yourself" in body
    # The Help Desk survives as the fallback it actually is, not the first step.
    assert "email the Help Desk below and we will reset it" not in message.body_html
    assert "we will reset it" not in message.body_text


def test_the_reset_destination_is_a_link_not_a_url_to_retype():
    """Self-service that starts with transcribing a 33-character host is not."""
    html_body = handout().body_html
    assert 'href="https://passwordreset.microsoftonline.com"' in html_body
    # Shown without the scheme: it is a label, and the anchor carries the target.
    assert ">passwordreset.microsoftonline.com</a>" in html_body


def test_the_reset_paragraph_names_what_the_flow_will_ask_for():
    """Someone who never registered security info cannot finish the reset no
    matter how clear the link is, so they are told before they click, and told
    where to go instead."""
    for body in (handout().body_text, handout().body_html):
        assert "security info" in body
        assert "helpdesk@mvsu.edu" in body


def test_an_empty_reset_url_returns_the_help_desk_wording():
    """A tenant without SSPR enabled must not send people to a page they cannot
    complete. Empty is a decision, so it is honoured rather than defaulted."""
    message = handout(password_reset_url="")
    for body in (message.body_text, message.body_html):
        assert "passwordreset" not in body
        # Collapsed: the text part is wrapped, so the sentence spans two lines.
        assert "we will reset it" in " ".join(body.split())


def test_a_new_account_says_nothing_about_resetting():
    """It has a temporary password in hand; a reset link there is noise."""
    message = handout(new_account=True)
    assert "passwordreset.microsoftonline.com" not in message.body_html
    assert "Reset it yourself" not in message.body_text


def test_a_custom_reset_url_is_shown_without_its_scheme():
    message = handout(password_reset_url="https://password.mvsu.edu/reset/")
    assert "password.mvsu.edu/reset" in message.body_text
    assert "https://password.mvsu.edu/reset" not in message.body_text
    assert 'href="https://password.mvsu.edu/reset/"' in message.body_html


def test_the_wrapped_text_part_stays_readable_on_a_phone():
    """The reset sentences carry a URL and a mailbox from config, so unlike the
    hand-set lines around them their length is not knowable at authoring time."""
    body = handout(password_reset_url="https://password.mvsu.edu/self-service/reset").body_text
    assert max(len(line) for line in body.splitlines()) <= 78
