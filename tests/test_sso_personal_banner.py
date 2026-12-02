"""Personal address for the SSO handout: Banner's HOM1, then HOM2, first.

"The personal address on file" used to mean the FINAID a source export carried
on the day the account was imported — stale for anyone whose address changed,
and missing for every account Warden did not create. Banner holds the current
one in GOREMAL. Personal mode now reads the student's active rows in
`banner.personal_email_codes` order (HOM1, then HOM2) and falls back to the
recorded FINAID only when Banner has none or cannot be read, and every row says
which source it used.
"""

from __future__ import annotations

from app.banner.oracle import BannerOracleClient, BannerOracleConfig
from app.notifications.addresses import is_deliverable
from app.services.sso_dispatch_service import ADDRESS_PERSONAL
from tests.test_sso_dispatch import (
    DETAIL,
    RecordingSender,
    _job_with_personal_address,
    _patched_render,
    _service,
)

ID = DETAIL["extension_attribute3"].upper()
ACCOUNT = [{"distinguished_name": DETAIL["distinguished_name"]}]


def _dispatch(service, *, dry_run=False):
    with _patched_render():
        return service.dispatch(ACCOUNT, address_mode=ADDRESS_PERSONAL, dry_run=dry_run)


def test_banner_hom1_wins_over_the_address_recorded_at_import(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(service.audit)  # john.personal@gmail.com from an old import
    asked = []

    def lookup(ids):
        asked.append(set(ids))
        return ["HOM1", "HOM2"], {ID: [("HOM1", "john.now@yahoo.com"), ("HOM2", "j@outlook.com")]}

    service.banner_lookup = lookup
    job = _dispatch(service)
    assert [m.to_address for m in sender.sent] == ["john.now@yahoo.com"]
    assert asked == [{ID}], "Banner is asked once, by the campus ID AD holds"
    source = job.rows[0]["notification_source"]
    assert "Banner HOM1" in source and "j@outlook.com" in source


def test_a_campus_address_in_banner_is_skipped_for_the_next_code(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    service.banner_lookup = lambda ids: (
        ["HOM1", "HOM2"],
        {ID: [("HOM1", "john.smith@students.mvsu.edu"), ("HOM2", "john@icloud.com")]},
    )
    job = _dispatch(service)
    assert [m.to_address for m in sender.sent] == ["john@icloud.com"]
    assert "Banner HOM2" in job.rows[0]["notification_source"]


def test_no_banner_address_falls_back_to_the_import_record_and_says_so(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(service.audit)
    job = _dispatch(service)
    assert [m.to_address for m in sender.sent] == ["john.personal@gmail.com"]
    source = job.rows[0]["notification_source"]
    assert "from job" in source and "Banner has no active HOM1/HOM2 address" in source


def test_banner_unreachable_falls_back_and_is_recorded_once(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    _job_with_personal_address(service.audit)

    def broken(ids):
        raise RuntimeError("ORA-12541: no listener")

    service.banner_lookup = broken
    job = _dispatch(service)
    assert [m.to_address for m in sender.sent] == ["john.personal@gmail.com"]
    assert "Banner could not be read" in job.rows[0]["notification_source"]
    assert [i["code"] for i in job.issues] == ["BANNER_PERSONAL_EMAIL_UNREAD"]


def test_nothing_anywhere_is_no_address(tmp_path) -> None:
    sender = RecordingSender()
    service = _service(tmp_path, sender=sender)
    job = _dispatch(service)
    assert sender.sent == []
    assert job.rows[0]["status"] == "NO_ADDRESS"
    assert "Banner has no active" in job.rows[0]["details"]


def test_campus_subdomains_are_never_a_personal_address() -> None:
    campus = ("mvsu.edu",)
    assert not is_deliverable("a@students.mvsu.edu", campus_domains=campus)
    assert not is_deliverable("a@mvsu.edu", campus_domains=campus)
    assert is_deliverable("a@notmvsu.edu", campus_domains=campus)


# ---------- the GOREMAL read ----------


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def execute(self, sql, binds):
        self.executed.append((sql, binds))

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def close(self):
        pass


def _client(rows):
    cursor = FakeCursor(rows)
    config = BannerOracleConfig(dsn="d", user="u", password="p", email_type_code="SCH")
    return BannerOracleClient(config, connection_factory=lambda: FakeConnection(cursor)), cursor


def test_goremal_rows_come_back_in_code_order_preferred_then_newest() -> None:
    client, cursor = _client(
        [
            ("v001", "PHN", "phone@x.com", "N", "20260101000000"),
            ("V001", "HOM2", "old2@x.com", "N", "20200101000000"),
            ("V001", "HOM2", "new2@x.com", "N", "20260101000000"),
            ("V001", "HOM1", "home@x.com", "N", "20190101000000"),
            ("V001", "HOM1", "HOME@x.com", "Y", "20180101000000"),
            ("V002", "HOM2", "two@x.com", "N", ""),
        ]
    )
    found = client.fetch_personal_emails(["v001", "V002", ""], ["HOM1", "HOM2", "PHN"])
    # HOM1's preferred row first; its same-address twin is not repeated.
    assert found["V001"] == [
        ("HOM1", "HOME@x.com"),
        ("HOM2", "new2@x.com"),
        ("HOM2", "old2@x.com"),
        ("PHN", "phone@x.com"),
    ]
    assert found["V002"] == [("HOM2", "two@x.com")]
    (sql, binds), = cursor.executed
    assert "goremal_status_ind = 'A'" in sql
    # Every value is a bind variable, codes included.
    assert set(binds.values()) == {"HOM1", "HOM2", "PHN", "V001", "V002"}


def test_no_ids_or_codes_reads_nothing() -> None:
    client, cursor = _client([])
    assert client.fetch_personal_emails([], ["HOM1"]) == {}
    assert client.fetch_personal_emails(["V1"], []) == {}
    assert cursor.executed == []


def test_the_default_codes_are_hom1_then_hom2_and_a_phn_row_is_ignored(monkeypatch) -> None:
    from app.services.banner_email_service import BannerEmailService

    service = BannerEmailService.__new__(BannerEmailService)
    service.config = {}
    assert service.personal_email_codes() == ["HOM1", "HOM2"]
    client, _cursor = _client([("V001", "PHN", "phone@x.com", "N", ""), ("V001", "HOM2", "h2@x.com", "N", "")])
    assert client.fetch_personal_emails(["V001"], service.personal_email_codes()) == {"V001": [("HOM2", "h2@x.com")]}
