"""On-demand dispatch of the student SSO handout.

The invariants worth protecting are the automatic notice's, plus one this path
adds: a dry run never sends and never writes a PDF, a live send is refused while
the config switch is off, a non-student account is reported rather than mailed,
and the handout is built from what Active Directory says the account is *now*,
not from whatever the calling screen happened to pass in.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.audit.logger import AuditLogger
from app.notifications.sender import SendResult
from app.security.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    DESTRUCTIVE_ROUTES,
    NOTIFICATION_SEND,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
)
from app.services.sso_dispatch_service import (
    ADDRESS_CAMPUS,
    ADDRESS_CUSTOM,
    ADDRESS_PERSONAL,
    STATUS_DRY_SEND,
    STATUS_FAILED,
    STATUS_NO_ADDRESS,
    STATUS_NOT_ELIGIBLE,
    STATUS_NOT_SENT_CAP,
    STATUS_SENT,
    SsoDispatchService,
    dispatch_config,
)

ROUTE = ("POST", "/api/notifications/sso-document")

DETAIL = {
    "distinguished_name": "CN=John Smith,OU=process,DC=mvsu,DC=edu",
    "display_name": "John Smith",
    "given_name": "John",
    "surname": "Smith",
    "sam_account_name": "john.smith",
    "mail": "john.smith@mvsu.edu",
    "user_principal_name": "john.smith@mvsu.edu",
    "extension_attribute1": "Student",
    "extension_attribute3": "V00140346",
    "enabled": True,
}


class RecordingSender:
    def __init__(self, result: SendResult | None = None) -> None:
        self.sent = []
        self.result = result or SendResult(sent=True)

    def send(self, message):
        self.sent.append(message)
        return self.result


class FakeAdClient:
    """Just enough of ADClient: a context manager with get_user_detail."""

    def __init__(self, details: dict[str, dict] | None = None) -> None:
        self.details = details or {DETAIL["distinguished_name"]: DETAIL}

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def get_user_detail(self, user_dn: str) -> dict:
        if user_dn not in self.details:
            raise ValueError(f"User not found: {user_dn}")
        return dict(self.details[user_dn])


def _config(**overrides) -> dict:
    sso_document = {
        "enabled": True,
        "subject": "Your MVSU SSO account — login instructions",
        "max_per_run": 250,
        "stop_after_failures": 5,
    }
    sso_document.update(overrides)
    return {
        "domains": {"student": "mvsu.edu", "staff": "mvsu.edu"},
        "student_sso_documents": {"enabled": True, "operations": {}},
        "notifications": {
            "account_created": {
                "from_address": "helpdesk@mvsu.edu",
                "reply_to": "helpdesk@mvsu.edu",
            },
            "sso_document": sso_document,
        },
    }


def _service(tmp_path, *, config: dict | None = None, sender=None, details=None) -> SsoDispatchService:
    service = SsoDispatchService(sender=sender)
    service.config = config or _config()
    service.audit = AuditLogger(tmp_path / "audit")
    # reload_config would re-read the install's real config.yaml mid-dispatch.
    service.reload_config = lambda: None  # type: ignore[method-assign]
    service._ad_client = lambda: FakeAdClient(details)  # type: ignore[method-assign]
    # Banner answers "nothing on file" unless a test says otherwise, so a dev box
    # with BANNER_DB_* in its .env never reaches the real database from a test.
    service.banner_lookup = lambda ids: (["HOM1", "HOM2"], {})
    return service


def _patched_render():
    """Render a stand-in PDF — ReportLab's output is not what these tests check."""
    return patch(
        "app.documents.student_sso.StudentSsoDocumentService._render_pdf",
        staticmethod(lambda document: b"%PDF-1.7\nmock"),
    )


# ---------------------------------------------------------------- config


def test_mailbox_falls_back_to_the_account_created_settings() -> None:
    cfg = dispatch_config(_config())
    assert cfg["from_address"] == "helpdesk@mvsu.edu"
    assert cfg["reply_to"] == "helpdesk@mvsu.edu"


def test_enabled_never_falls_back_to_the_automatic_notice() -> None:
    """Arming create-time mail must not silently arm the manual button too."""
    config = {
        "notifications": {"account_created": {"enabled": True, "from_address": "helpdesk@mvsu.edu"}},
    }
    assert dispatch_config(config)["enabled"] is False


# ---------------------------------------------------------------- dry run


def test_dry_run_resolves_without_sending_or_writing(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)

    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_CAMPUS,
        dry_run=True,
    )

    assert [row["status"] for row in job.rows] == [STATUS_DRY_SEND]
    assert "john.smith@mvsu.edu" in job.rows[0]["details"]
    assert sender.sent == []
    assert job.artifacts == []


def test_dry_run_is_allowed_while_sending_is_switched_off(tmp_path) -> None:
    service = _service(tmp_path, config=_config(enabled=False))
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        dry_run=True,
    )
    assert job.rows[0]["status"] == STATUS_DRY_SEND


def test_live_send_is_refused_while_switched_off(tmp_path) -> None:
    service = _service(tmp_path, config=_config(enabled=False), sender=RecordingSender())
    with pytest.raises(ValueError, match="notifications.sso_document.enabled"):
        service.dispatch([{"distinguished_name": DETAIL["distinguished_name"]}], dry_run=False)


def test_an_empty_selection_is_refused(tmp_path) -> None:
    service = _service(tmp_path)
    with pytest.raises(ValueError, match="at least one account"):
        service.dispatch([], dry_run=True)


def test_an_unknown_address_mode_is_refused(tmp_path) -> None:
    service = _service(tmp_path)
    with pytest.raises(ValueError, match="address_mode"):
        service.dispatch([{"distinguished_name": DETAIL["distinguished_name"]}], address_mode="wat")


# ---------------------------------------------------------------- live send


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


def test_live_send_attaches_the_pdf_and_records_the_artifact(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)

    with _patched_render():
        job = service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            address_mode=ADDRESS_CAMPUS,
            dry_run=False,
        )

    assert [row["status"] for row in job.rows] == [STATUS_SENT]
    assert job.notification_summary["sent"] == 1
    assert len(sender.sent) == 1
    message = sender.sent[0]
    assert message.to_address == "john.smith@mvsu.edu"
    assert message.from_address == "helpdesk@mvsu.edu"
    attached = visible_attachments(message)
    assert len(attached) == 1
    assert attached[0].filename.endswith(".pdf")
    assert [a["kind"] for a in job.artifacts] == ["student_sso_pdf"]
    assert job.rows[0]["student_sso_artifact_id"] == job.artifacts[0]["artifact_id"]


def test_the_reissue_wording_promises_no_temporary_password(tmp_path) -> None:
    """An existing account's password is not knowable here, so it is not claimed."""
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            dry_run=False,
        )
    body = sender.sent[0].body_text
    assert "Temporary password" not in body
    assert "john.smith" in body


def test_the_new_account_wording_carries_the_formula_not_a_password(tmp_path) -> None:
    """The worked example is a generic one, never solved for the recipient.

    The recipient here is deliberately *not* the example's John Smith: with the
    same name and ID the two are indistinguishable, and the thing under test is
    that this account's own formula is never worked out.
    """
    dn = "CN=Maya Robinson,OU=process,DC=mvsu,DC=edu"
    details = {
        dn: {
            **DETAIL,
            "distinguished_name": dn,
            "display_name": "Maya Robinson",
            "given_name": "Maya",
            "surname": "Robinson",
            "sam_account_name": "maya.robinson",
            "mail": "maya.robinson@mvsu.edu",
            "extension_attribute3": "V00255444",
        }
    }
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender, details=details)
    with _patched_render():
        service.dispatch([{"distinguished_name": dn}], new_account=True, dry_run=False)
    body = sender.sent[0].body_text
    assert "Temporary password" in body
    assert "University ID" in body
    # The generic illustration is present…
    assert "V00140346@JS" in body
    # …and this account's actual password is not.
    assert "V00255444@MR" not in body


def test_ad_is_authoritative_over_what_the_caller_passed(tmp_path) -> None:
    """A Jobs report row records what an import planned, not what AD now holds."""
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch(
            [
                {
                    "distinguished_name": DETAIL["distinguished_name"],
                    "sam_account_name": "stale.name",
                    "mail": "stale.name@mvsu.edu",
                }
            ],
            dry_run=False,
        )
    assert sender.sent[0].to_address == "john.smith@mvsu.edu"
    assert "stale.name" not in sender.sent[0].body_text


# ---------------------------------------------------------------- addressing


def test_custom_mode_sends_every_row_to_the_typed_address(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            address_mode=ADDRESS_CUSTOM,
            to_address="advisor@example.org",
            dry_run=False,
        )
    assert sender.sent[0].to_address == "advisor@example.org"


def test_custom_mode_prefers_a_per_row_address(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"], "to_address": "row@example.org"}],
            address_mode=ADDRESS_CUSTOM,
            to_address="fallback@example.org",
            dry_run=False,
        )
    assert sender.sent[0].to_address == "row@example.org"


def test_a_malformed_typed_address_is_reported_not_sent(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_CUSTOM,
        to_address="not-an-address",
        dry_run=True,
    )
    assert job.rows[0]["status"] == STATUS_NO_ADDRESS
    assert sender.sent == []


def test_personal_mode_uses_the_source_row_address(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch(
            # What a Jobs report row sends: its DN, its own campus ID, its FINAID.
            [{
                "distinguished_name": DETAIL["distinguished_name"],
                "extension_attribute3": DETAIL["extension_attribute3"],
                "finaid": "jsmith@gmail.com",
            }],
            address_mode=ADDRESS_PERSONAL,
            dry_run=False,
        )
    assert sender.sent[0].to_address == "jsmith@gmail.com"


def test_personal_mode_without_an_address_on_file_is_a_work_list_not_a_failure(tmp_path) -> None:
    service = _service(tmp_path, sender=RecordingSender())
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_PERSONAL,
        dry_run=True,
    )
    assert job.rows[0]["status"] == STATUS_NO_ADDRESS
    assert job.notification_summary["no_address"] == 1
    assert job.notification_summary["failed"] == 0


# ---------------------------------------------------------------- eligibility


STAFF_DN = "CN=Pat Staff,OU=MVSU Employees,DC=mvsu,DC=edu"
STAFF = {
    **DETAIL,
    "distinguished_name": STAFF_DN,
    "extension_attribute1": "Staff",
    "display_name": "Pat Staff",
    "given_name": "Pat",
    "surname": "Staff",
    "sam_account_name": "pat.staff",
    "mail": "pat.staff@mvsu.edu",
    "user_principal_name": "pat.staff@mvsu.edu",
    # extensionAttribute3 holds an employee ID for staff exactly as it holds a
    # student one — the import maps `ID` there for both formats.
    "extension_attribute3": "E0044120",
}


def test_a_staff_account_is_mailed_like_any_other(tmp_path) -> None:
    """The handout is not student-only. It says "University ID", and staff have one."""
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender, details={STAFF_DN: STAFF})
    with _patched_render():
        job = service.dispatch([{"distinguished_name": STAFF_DN}], dry_run=False)
    assert [row["status"] for row in job.rows] == [STATUS_SENT]
    assert sender.sent[0].to_address == "pat.staff@mvsu.edu"
    assert "pat.staff" in sender.sent[0].body_text
    assert [a["kind"] for a in job.artifacts] == ["student_sso_pdf"]


def test_a_mixed_selection_mails_students_and_staff_in_one_run(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(
        tmp_path,
        sender=sender,
        details={DETAIL["distinguished_name"]: DETAIL, STAFF_DN: STAFF},
    )
    with _patched_render():
        job = service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}, {"distinguished_name": STAFF_DN}],
            dry_run=False,
        )
    assert [row["status"] for row in job.rows] == [STATUS_SENT, STATUS_SENT]
    assert [m.to_address for m in sender.sent] == ["john.smith@mvsu.edu", "pat.staff@mvsu.edu"]


def test_an_account_without_a_campus_id_is_reported(tmp_path) -> None:
    dn = "CN=No Id,OU=process,DC=mvsu,DC=edu"
    details = {dn: {**DETAIL, "distinguished_name": dn, "extension_attribute3": ""}}
    service = _service(tmp_path, details=details)
    job = service.dispatch([{"distinguished_name": dn}], dry_run=True)
    assert job.rows[0]["status"] == STATUS_NOT_ELIGIBLE


def test_the_ineligible_row_names_what_is_missing(tmp_path) -> None:
    """"Not eligible" is not actionable; "needs a campus ID" is."""
    dn = "CN=Sparse,OU=process,DC=mvsu,DC=edu"
    details = {
        dn: {
            **DETAIL,
            "distinguished_name": dn,
            "extension_attribute3": "",
            "sam_account_name": "",
        }
    }
    service = _service(tmp_path, details=details)
    job = service.dispatch([{"distinguished_name": dn}], dry_run=True)
    details_text = job.rows[0]["details"]
    assert "extensionAttribute3" in details_text
    assert "a username" in details_text
    # The two it does have must not be named as missing.
    assert "display name" not in details_text
    assert "campus email" not in details_text


def test_a_missing_account_fails_its_row_and_not_the_run(tmp_path) -> None:
    service = _service(tmp_path, sender=RecordingSender())
    with _patched_render():
        job = service.dispatch(
            [
                {"distinguished_name": "CN=Gone,OU=process,DC=mvsu,DC=edu"},
                {"distinguished_name": DETAIL["distinguished_name"]},
            ],
            dry_run=False,
        )
    assert [row["status"] for row in job.rows] == [STATUS_FAILED, STATUS_SENT]


# ---------------------------------------------------------------- limits


def test_the_per_run_cap_stops_extra_rows_from_being_mailed(tmp_path) -> None:
    second_dn = "CN=Jane Smith,OU=process,DC=mvsu,DC=edu"
    details = {
        DETAIL["distinguished_name"]: DETAIL,
        second_dn: {**DETAIL, "distinguished_name": second_dn, "sam_account_name": "jane.smith"},
    }
    sender = RecordingSender()
    service = _service(tmp_path, config=_config(max_per_run=1), sender=sender, details=details)
    with _patched_render():
        job = service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}, {"distinguished_name": second_dn}],
            dry_run=False,
        )
    assert [row["status"] for row in job.rows] == [STATUS_SENT, STATUS_NOT_SENT_CAP]
    assert len(sender.sent) == 1


def test_repeated_send_failures_abort_the_run(tmp_path) -> None:
    dns = [f"CN=User {index},OU=process,DC=mvsu,DC=edu" for index in range(4)]
    details = {
        dn: {**DETAIL, "distinguished_name": dn, "sam_account_name": f"user{index}"}
        for index, dn in enumerate(dns)
    }
    sender = RecordingSender(SendResult(sent=False, detail="mailbox unavailable"))
    service = _service(
        tmp_path,
        config=_config(stop_after_failures=2),
        sender=sender,
        details=details,
    )
    with _patched_render():
        job = service.dispatch([{"distinguished_name": dn} for dn in dns], dry_run=False)

    statuses = [row["status"] for row in job.rows]
    assert statuses[:2] == [STATUS_FAILED, STATUS_FAILED]
    assert set(statuses[2:]) == {"NOT_ATTEMPTED"}
    assert len(sender.sent) == 2
    assert any(issue["code"] == "SSO_DISPATCH_ABORTED" for issue in job.issues)


# ---------------------------------------------------------------- authorization


def test_the_route_is_classified_and_typed_confirmation_gated() -> None:
    assert ROUTE_PERMISSIONS[ROUTE] == NOTIFICATION_SEND
    assert DESTRUCTIVE_ROUTES[ROUTE] == "SEND"


def test_operators_may_send_and_readers_may_not() -> None:
    assert NOTIFICATION_SEND in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert NOTIFICATION_SEND not in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]


# ---------------------------------------------------------------------------
# the printable copy is optional
# ---------------------------------------------------------------------------


def test_the_pdf_can_be_left_off_and_the_body_still_carries_the_handout(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        attach_pdf=False,
        dry_run=False,
    )
    message = sender.sent[0]
    assert visible_attachments(message) == ()
    assert job.artifacts == []
    assert "john.smith" in message.body_text
    assert "john.smith" in message.body_html
    assert job.rows[0]["status"] == STATUS_SENT
    assert "no PDF attached" in job.rows[0]["details"]


def test_attaching_the_pdf_is_still_the_default(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch([{"distinguished_name": DETAIL["distinguished_name"]}], dry_run=False)
    assert len(visible_attachments(sender.sent[0])) == 1


# ---------------------------------------------------------------------------
# a typed list of addresses
# ---------------------------------------------------------------------------


def test_a_typed_list_sends_a_copy_to_each_address(tmp_path) -> None:
    """An operator who pastes two addresses is asking for two copies.

    This is the one place several destinations are right: it is explicit intent
    from a person, where two addresses in a FINAID cell are a source export
    whose second value may be a parent's.
    """
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        job = service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            address_mode=ADDRESS_CUSTOM,
            to_address="dean@mvsu.edu, registrar@mvsu.edu",
            dry_run=False,
        )

    assert [m.to_address for m in sender.sent] == ["dean@mvsu.edu", "registrar@mvsu.edu"]
    # One row per account, however many copies went out.
    assert len(job.rows) == 1
    assert job.rows[0]["status"] == STATUS_SENT
    assert job.rows[0]["notification_address"] == "dean@mvsu.edu, registrar@mvsu.edu"


def test_each_copy_is_addressed_only_to_its_own_recipient(tmp_path) -> None:
    """Nobody in the list learns who else received it."""
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            address_mode=ADDRESS_CUSTOM,
            to_address="one@example.org; two@example.org",
            dry_run=False,
        )
    for message in sender.sent:
        assert "@" in message.to_address
        assert "," not in message.to_address


def test_a_bad_address_anywhere_in_the_list_stops_the_send(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_CUSTOM,
        to_address="good@example.org, not-an-address",
        dry_run=False,
    )
    assert sender.sent == []
    assert job.rows[0]["status"] == STATUS_NO_ADDRESS
    assert "not-an-address" in job.rows[0]["details"]


def test_a_dry_run_names_every_address_it_would_use(tmp_path) -> None:
    service = _service(tmp_path, sender=RecordingSender())
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_CUSTOM,
        to_address="one@example.org, two@example.org",
        dry_run=True,
    )
    assert "one@example.org, two@example.org" in job.rows[0]["details"]


# ---------------------------------------------------------------------------
# the personal address, recovered from job history
# ---------------------------------------------------------------------------


def _job_with_personal_address(audit, **row_overrides):
    """A past import job that recorded a personal address for John Smith."""
    row = {
        "status": "CREATED",
        "sam_account_name": DETAIL["sam_account_name"],
        "extension_attribute3": DETAIL["extension_attribute3"],
        "display_name": DETAIL["display_name"],
        "finaid": "john.personal@gmail.com",
        "work1": "",
    }
    row.update(row_overrides)
    job = audit.create_job(dry_run=False, source_files=["roster.csv"], run_type="import")
    job.rows.append(row)
    audit.save_job(job)
    return job


def test_the_account_card_can_reach_the_personal_address_a_job_recorded(tmp_path) -> None:
    """Active Directory has no personal-address attribute.

    So "personal address on file" used to be an option only the Jobs screen
    could honour — the account card had no way to know one. It reads the job
    that created the account instead.
    """
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(service.audit)

    with _patched_render():
        job = service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            address_mode=ADDRESS_PERSONAL,
            dry_run=False,
        )

    assert [m.to_address for m in sender.sent] == ["john.personal@gmail.com"]
    assert job.rows[0]["status"] == STATUS_SENT
    assert "from job" in job.rows[0]["notification_source"]


def test_an_address_on_the_row_still_wins_over_history(tmp_path) -> None:
    """History is a record of what an export once said; the row is now."""
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(service.audit)

    with _patched_render():
        service.dispatch(
            [{
                "distinguished_name": DETAIL["distinguished_name"],
                "extension_attribute3": DETAIL["extension_attribute3"],
                "finaid": "current@example.org",
            }],
            address_mode=ADDRESS_PERSONAL,
            dry_run=False,
        )
    assert [m.to_address for m in sender.sent] == ["current@example.org"]


def test_an_account_history_knows_nothing_about_is_reported_not_sent(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)

    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_PERSONAL,
        dry_run=False,
    )
    assert sender.sent == []
    assert job.rows[0]["status"] == STATUS_NO_ADDRESS


def test_history_is_read_once_for_a_whole_run(tmp_path) -> None:
    """Four hundred accounts must not mean four hundred passes over history."""
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(service.audit)

    calls = []
    real = service.audit.find_personal_addresses
    service.audit.find_personal_addresses = lambda keys=None, **kw: (calls.append(keys), real(keys, **kw))[1]

    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}] * 3,
            address_mode=ADDRESS_PERSONAL,
            dry_run=True,
        )
    assert len(calls) == 1


def test_the_reissue_offers_self_service_reset_by_default(tmp_path) -> None:
    """A reissue is a forgotten-password errand more often than anything else,
    and the tenant already lets people do that themselves."""
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            dry_run=False,
        )
    body = sender.sent[0].body_text
    assert "passwordreset.microsoftonline.com" in body
    assert "Reset it yourself" in body


def test_a_configured_reset_url_reaches_the_sent_message(tmp_path) -> None:
    """The whole point of the setting is that an institution can front the
    portal with its own page — so it has to survive the trip to the mail."""
    config = _config()
    config["notifications"]["password_reset_url"] = "https://password.mvsu.edu"
    sender = RecordingSender()
    service = _service(tmp_path, config=config, sender=sender)
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            dry_run=False,
        )
    body = sender.sent[0].body_html
    assert 'href="https://password.mvsu.edu"' in body
    assert "passwordreset.microsoftonline.com" not in body


def test_disabling_self_service_reset_falls_back_to_the_help_desk(tmp_path) -> None:
    """A tenant without SSPR enabled must not send people to a page they cannot
    complete."""
    config = _config()
    config["notifications"]["password_reset_url"] = ""
    sender = RecordingSender()
    service = _service(tmp_path, config=config, sender=sender)
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            dry_run=False,
        )
    body = " ".join(sender.sent[0].body_text.split())
    assert "passwordreset" not in body
    assert "we will reset it" in body


# ---------------------------------------------------------------------------
# the personal address must be this person's — never a collision's
# ---------------------------------------------------------------------------
#
# A new student named John Smith collides with the existing john.smith@ at
# import: the row is NEEDS_REVIEW, its derived mail and its candidate DN are the
# *existing* account's, and its FINAID is the *new* student's. Both the Jobs
# report path and the history lookup used to hand that FINAID to the existing
# John Smith's handout.

NEW_PERSON_ID = "V00777777"


def test_a_collided_report_row_does_not_send_one_persons_handout_to_another(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        job = service.dispatch(
            [{
                "distinguished_name": DETAIL["distinguished_name"],  # the existing account
                "extension_attribute3": NEW_PERSON_ID,                # the new person's row
                "finaid": "new.person@gmail.com",
            }],
            address_mode=ADDRESS_PERSONAL,
            dry_run=False,
        )
    assert sender.sent == []
    assert job.rows[0]["status"] == STATUS_NO_ADDRESS
    assert NEW_PERSON_ID in job.rows[0]["details"]
    assert "different person" in job.rows[0]["details"]


def test_a_report_row_with_no_account_sends_nothing(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    with _patched_render():
        job = service.dispatch(
            [{
                "sam_account_name": "john.smith2",
                "mail": "john.smith2@mvsu.edu",
                "display_name": "John Smith",
                "extension_attribute3": NEW_PERSON_ID,
                "finaid": "new.person@gmail.com",
            }],
            address_mode=ADDRESS_PERSONAL,
            dry_run=False,
        )
    assert sender.sent == []
    assert job.rows[0]["status"] in {STATUS_NO_ADDRESS, "NOT_ELIGIBLE"}


def test_an_account_with_no_campus_id_gets_no_carried_address(tmp_path) -> None:
    sender = RecordingSender()
    no_id = {**DETAIL, "extension_attribute3": ""}
    service = _service(tmp_path, sender=sender, details={DETAIL["distinguished_name"]: no_id})
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"], "extension_attribute3": "", "finaid": "x@gmail.com"}],
        address_mode=ADDRESS_PERSONAL,
        dry_run=True,
    )
    assert job.rows[0]["status"] in {STATUS_NO_ADDRESS, "NOT_ELIGIBLE"}


def test_history_ignores_a_collided_row_that_shares_the_accounts_address(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(
        service.audit,
        status="NEEDS_REVIEW",
        extension_attribute3=NEW_PERSON_ID,
        sam_account_name=DETAIL["sam_account_name"],
        mail=DETAIL["mail"],
        finaid="new.person@gmail.com",
    )
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_PERSONAL,
        dry_run=False,
    )
    assert sender.sent == []
    assert job.rows[0]["status"] == STATUS_NO_ADDRESS


def test_history_ignores_a_created_row_for_another_campus_id_with_the_same_username(tmp_path) -> None:
    # The username was someone else's once (renamed or deleted since).
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(
        service.audit,
        extension_attribute3=NEW_PERSON_ID,
        finaid="previous.holder@gmail.com",
    )
    job = service.dispatch(
        [{"distinguished_name": DETAIL["distinguished_name"]}],
        address_mode=ADDRESS_PERSONAL,
        dry_run=True,
    )
    assert job.rows[0]["status"] == STATUS_NO_ADDRESS


def test_history_finds_the_address_by_campus_id_after_a_rename(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(service.audit, sam_account_name="jsmith.old", mail="jsmith.old@mvsu.edu")
    with _patched_render():
        service.dispatch(
            [{"distinguished_name": DETAIL["distinguished_name"]}],
            address_mode=ADDRESS_PERSONAL,
            dry_run=False,
        )
    assert [m.to_address for m in sender.sent] == ["john.personal@gmail.com"]


@pytest.mark.parametrize(
    "job_kwargs",
    [
        {"dry_run": True, "run_type": "import"},
        {"dry_run": False, "run_type": "sso_dispatch"},
        {"dry_run": False, "run_type": "preview"},
    ],
)
def test_history_reads_only_live_issuance_jobs(tmp_path, job_kwargs) -> None:
    service = _service(tmp_path, sender=RecordingSender())
    job = service.audit.create_job(source_files=["roster.csv"], **job_kwargs)
    job.rows.append({
        "status": "CREATED",
        "extension_attribute3": DETAIL["extension_attribute3"],
        "finaid": "wrong.place@gmail.com",
    })
    service.audit.save_job(job)
    assert service.audit.find_personal_addresses() == {}
