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
    assert "your student ID" in message.body_text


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
    attachment = message.to_graph_payload()["message"]["attachments"][0]
    assert attachment["@odata.type"] == "#microsoft.graph.fileAttachment"
    assert attachment["name"] == "doc.pdf"
    assert attachment["contentType"] == "application/pdf"
    assert base64.b64decode(attachment["contentBytes"]) == b"%PDF-1.4 x"


def test_no_attachments_key_when_there_are_none():
    assert "attachments" not in build().to_graph_payload()["message"]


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


def test_attached_guide_is_mentioned_only_when_something_is_attached():
    with_pdf = build(attachments=(Attachment(filename="doc.pdf", content_bytes=b"%PDF"),))
    assert "The attached guide" in with_pdf.body_text
    assert "The attached guide" in with_pdf.body_html

    without_pdf = build()
    assert "attached" not in without_pdf.body_text
    assert "attached" not in without_pdf.body_html


def test_next_steps_paragraph_is_dropped_entirely_when_nothing_applies():
    """Neither claim holds: no prompt promised, no attachment referenced."""
    message = build(force_password_change=False)
    assert "The attached guide" not in message.body_text
    assert "You will be asked" not in message.body_text
    # The security nudge still stands on its own.
    assert "please change the temporary password" in message.body_text


def test_display_name_is_html_escaped():
    message = build(display_name="Mary <script>alert(1)</script> Jones")
    assert "<script>" not in message.body_html
    assert "&lt;script&gt;" in message.body_html


def test_missing_display_name_degrades_to_a_plain_greeting():
    message = build(display_name="")
    assert message.body_text.startswith("Hello,")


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
    for body in (message.body_text, message.body_html):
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


def test_the_help_desk_number_dials_from_the_message():
    html_body = handout().body_html
    assert 'href="tel:+16622548404"' in html_body
    assert "662-254-8404" in handout().body_text


def test_the_handout_explains_itself_to_an_unintended_recipient():
    message = handout()
    for body in (message.body_text, message.body_html):
        assert "Mississippi Valley State University" in body
        assert "were not expecting it" in body


def test_a_note_reaches_both_parts():
    message = handout(note="Your account was migrated on 4 August.")
    assert "migrated on 4 August" in message.body_text
    assert "migrated on 4 August" in message.body_html


def test_values_are_escaped_into_the_html():
    message = handout(sam_account_name="a&b", campus_email="a&b@mvsu.edu")
    assert "a&amp;b" in message.body_html
    assert "a&b@mvsu.edu" not in message.body_html
