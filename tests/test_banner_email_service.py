"""The service's row shape, which the account card reads.

The client backends are covered in their own tests; what matters here is that
what a backend reports survives onto the job row, because a plan the operator
cannot see is a plan they cannot check before confirming.
"""

import pytest

from app.services.banner_email_service import BannerEmailService


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def update_student_email(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


@pytest.fixture
def service(monkeypatch):
    instance = BannerEmailService()
    # Keep the real job object; only stop it reaching disk.
    monkeypatch.setattr(instance.audit, "save_job", lambda job: None)
    monkeypatch.setattr(BannerEmailService, "reload_config", lambda self: None)
    return instance


def _run(service, monkeypatch, result):
    client = StubClient(result)
    monkeypatch.setattr(BannerEmailService, "build_client", lambda self: client)
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")
    job = service.update_student_emails(
        [{"student_id": "200293426", "email_address": "celeste.brown@mvsu.edu"}],
        dry_run=True,
    )
    return job.rows[0], client


def test_row_carries_what_the_post_would_disturb(service, monkeypatch):
    row, _ = _run(
        service,
        monkeypatch,
        {
            "status": "DRY_RUN",
            "action": "INSERT",
            "pidm": 70442,
            "email_type": "SCH",
            "old_email": "",
            "new_email": "celeste.brown@mvsu.edu",
            "changed": True,
            "superseded_emails": ["old@mvsu.edu"],
            "preferred_cleared": ["CAMP campus@mvsu.edu"],
            "message": "Warden would add the SCH email row.",
        },
    )

    assert row["status"] == "DRY_RUN"
    assert row["pidm"] == 70442
    assert row["banner_action"] == "INSERT"
    assert row["superseded_emails"] == ["old@mvsu.edu"]
    assert row["preferred_cleared"] == ["CAMP campus@mvsu.edu"]
    assert row["backend"] == "oracle"


def test_a_backend_that_reports_neither_leaves_the_row_empty_not_missing(service, monkeypatch):
    # The ORDS client returns neither key. The account card reads them
    # unconditionally, so they have to be present and empty rather than absent.
    row, _ = _run(
        service,
        monkeypatch,
        {"status": "DRY_RUN", "changed": True, "new_email": "celeste.brown@mvsu.edu"},
    )

    assert row["superseded_emails"] == []
    assert row["preferred_cleared"] == []


def test_the_normalized_id_and_address_are_what_reach_the_backend(service, monkeypatch):
    client = StubClient({"status": "DRY_RUN", "changed": False})
    monkeypatch.setattr(BannerEmailService, "build_client", lambda self: client)
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")

    service.update_student_emails(
        [{"student_id": "  200293426 ", "email_address": " Celeste.Brown@MVSU.edu "}],
        dry_run=True,
    )

    assert client.calls[0]["student_id"] == "200293426"
    assert client.calls[0]["email_address"] == "celeste.brown@mvsu.edu"
    assert client.calls[0]["dry_run"] is True


def test_a_campus_id_twice_in_one_batch_is_sent_once(service, monkeypatch):
    # Duplicate campus IDs are a known condition in this directory — the Users
    # workspace has a whole tab for them — so a directory selection can carry
    # two AD accounts claiming one Banner person. The second must not overwrite
    # what the first just posted.
    client = StubClient({"status": "DRY_RUN", "changed": True, "action": "INSERT"})
    monkeypatch.setattr(BannerEmailService, "build_client", lambda self: client)
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")

    job = service.update_student_emails(
        [
            {"student_id": "200293426", "email_address": "celeste.brown@mvsu.edu"},
            {"student_id": "200293426", "email_address": "c.brown@mvsu.edu"},
        ],
        dry_run=True,
    )

    assert len(client.calls) == 1
    assert job.rows[1]["status"] == "DUPLICATE_REQUEST"
    assert job.rows[1]["changed"] is False


def test_one_bad_row_does_not_stop_the_batch(service, monkeypatch):
    client = StubClient({"status": "DRY_RUN", "changed": True, "action": "INSERT"})
    monkeypatch.setattr(BannerEmailService, "build_client", lambda self: client)
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")

    job = service.update_student_emails(
        [
            {"student_id": "200293426", "email_address": "someone@gmail.com"},
            {"student_id": "200293427", "email_address": "celeste.brown@mvsu.edu"},
        ],
        dry_run=True,
    )

    assert job.rows[0]["status"] == "FAILED"
    assert "domain" in job.rows[0]["message"].lower()
    assert job.rows[1]["status"] == "DRY_RUN"


# ---------- firing from a live import ----------


def _import_job(service, rows, *, dry_run=False, run_type="import"):
    job = service.audit.create_job(
        dry_run=dry_run, source_files=[], run_type=run_type, target_ou="OU=x"
    )
    job.rows = rows
    return job


def _student_row(status="CREATED", number="200293426", mail="celeste.brown@mvsu.edu"):
    return {
        "status": status,
        "user_type": "student",
        "extension_attribute3": number,
        "mail": mail,
    }


def test_a_live_import_posts_the_identities_it_created(service, monkeypatch):
    client = StubClient({"status": "UPDATED", "changed": True, "action": "INSERT"})
    monkeypatch.setattr(BannerEmailService, "build_client", lambda self: client)
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")

    result = service.post_for_job(_import_job(service, [_student_row()]))

    assert result["status"] == "completed"
    assert result["posted"] == 1
    assert client.calls[0]["student_id"] == "200293426"
    assert client.calls[0]["dry_run"] is False


def test_a_dry_run_import_never_posts(service, monkeypatch):
    client = StubClient({"status": "DRY_RUN", "changed": True})
    monkeypatch.setattr(BannerEmailService, "build_client", lambda self: client)
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")

    result = service.post_for_job(
        _import_job(service, [_student_row(status="DRY_CREATE")], dry_run=True)
    )

    assert result["status"] == "skipped"
    assert client.calls == []


def test_an_import_with_no_student_identities_is_a_skip_not_a_failure(service, monkeypatch):
    client = StubClient({"status": "UPDATED", "changed": True})
    monkeypatch.setattr(BannerEmailService, "build_client", lambda self: client)
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")

    result = service.post_for_job(_import_job(service, [_student_row(status="FAILED")]))

    assert result["status"] == "skipped"
    assert client.calls == []


def test_an_unconfigured_install_skips_rather_than_failing_the_import(service, monkeypatch):
    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "unconfigured")

    result = service.post_for_job(_import_job(service, [_student_row()]))

    assert result["status"] == "skipped"
    assert "not configured" in result["reason"]


def test_a_banner_failure_never_fails_the_import(service, monkeypatch):
    # The accounts are already in AD by the time this runs. Raising here would
    # report a successful import as a failed request.
    def explode(self):
        raise RuntimeError("ORA-12514")

    monkeypatch.setattr(BannerEmailService, "backend", lambda self: "oracle")
    monkeypatch.setattr(BannerEmailService, "build_client", explode)

    result = service.post_for_job(_import_job(service, [_student_row()]))

    assert result["status"] == "failed"
    assert "ORA-12514" in result["message"]
