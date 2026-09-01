"""Filling extensionAttribute9 from Banner.

Banner holds a UCID for everyone it knows, so the value AD is missing already
exists in the system of record. What these cover is the restraint: the fill
writes only where AD is empty, and a disagreement is reported rather than
resolved.
"""

import pytest

from app.banner.oracle import BannerOracleClient, BannerOracleConfig, BannerOracleError

CONFIG = BannerOracleConfig(
    dsn="d", user="u", password="p", email_type_code="SCH",
)


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rowcount = -1

    def execute(self, statement, binds=None):
        self.connection.statements.append((" ".join(statement.split()), dict(binds or {})))
        wanted = {str(v).upper() for v in (binds or {}).values()}
        self._rows = [
            (campus_id, ucid)
            for campus_id, ucid in self.connection.ucids.items()
            if campus_id.upper() in wanted
        ]

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConnection:
    def __init__(self, ucids):
        self.ucids = ucids
        self.statements = []

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def build(ucids, config=CONFIG):
    connection = FakeConnection(ucids)
    return BannerOracleClient(config, connection_factory=lambda: connection), connection


def test_ucids_come_back_keyed_by_campus_id():
    client, connection = build({"200293426": "0A1B2C3DAA", "200293427": "0A1B2C3DBB"})

    found = client.fetch_ucids(["200293426", "200293427"])

    assert found == {"200293426": "0A1B2C3DAA", "200293427": "0A1B2C3DBB"}
    statement = connection.statements[0][0].lower()
    assert "gobumap" in statement
    assert "spriden_change_ind is null" in statement
    # Every ID is a bind variable; only the configured identifiers are text.
    assert connection.statements[0][1] == {"id0": "200293426", "id1": "200293427"}


def test_an_id_banner_has_no_ucid_for_is_simply_absent():
    # Not an empty string in the result: "Banner has nothing" and "Banner has
    # blank" would otherwise be indistinguishable to the caller, and one of
    # those is a reason to write nothing at all.
    client, _ = build({"200293426": "0A1B2C3DAA"})

    assert client.fetch_ucids(["200293426", "999999999"]) == {"200293426": "0A1B2C3DAA"}


def test_a_blank_ucid_in_banner_is_not_returned():
    client, _ = build({"200293426": "   "})

    assert client.fetch_ucids(["200293426"]) == {}


def test_no_ids_asks_banner_nothing():
    client, connection = build({"200293426": "0A1B2C3DAA"})

    assert client.fetch_ucids(["", "   "]) == {}
    assert connection.statements == []


def test_a_long_list_is_chunked_rather_than_refused():
    # Oracle rejects an IN list over 1000 entries, so a directory selection
    # bigger than that must not become a single doomed statement.
    ids = [f"{2000000 + index:09d}" for index in range(1500)]
    client, connection = build({ids[0]: "0A1B2C3DAA"})

    found = client.fetch_ucids(ids)

    assert found == {ids[0]: "0A1B2C3DAA"}
    assert len(connection.statements) == 2
    assert len(connection.statements[0][1]) == 1000
    assert len(connection.statements[1][1]) == 500


@pytest.mark.parametrize(
    "table,column,pidm",
    [
        ("GOBUMAP; drop table x", "GOBUMAP_UDC_ID", "GOBUMAP_PIDM"),
        ("GOBUMAP", "UDC_ID from dual --", "GOBUMAP_PIDM"),
        ("", "GOBUMAP_UDC_ID", "GOBUMAP_PIDM"),
    ],
)
def test_a_configured_identifier_that_is_not_one_is_refused(table, column, pidm):
    # Table and column names cannot be bind variables, so they are the one
    # thing here that reaches SQL as text. They are settings rather than
    # operator input, but a typo should fail loudly rather than interestingly.
    config = BannerOracleConfig(
        dsn="d", user="u", password="p", email_type_code="SCH",
        ucid_table=table, ucid_column=column, ucid_pidm_column=pidm,
    )
    client, connection = build({}, config=config)

    with pytest.raises(BannerOracleError, match="not a valid Oracle identifier"):
        client.fetch_ucids(["200293426"])
    assert connection.statements == []


def test_a_different_source_table_is_honoured():
    config = BannerOracleConfig(
        dsn="d", user="u", password="p", email_type_code="SCH",
        ucid_table="GORGUID", ucid_column="GORGUID_GUID", ucid_pidm_column="GORGUID_SURROGATE_ID",
    )
    client, connection = build({"200293426": "0A1B2C3DAA"}, config=config)

    client.fetch_ucids(["200293426"])

    statement = connection.statements[0][0].lower()
    assert "gorguid" in statement and "gorguid_guid" in statement


# ---------- the fill's decisions ----------


class FakeAdClient:
    def __init__(self, accounts):
        self.accounts = accounts
        self.writes = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get_user_detail(self, dn):
        if dn not in self.accounts:
            raise RuntimeError("no such object")
        return dict(self.accounts[dn])

    def update_user_attributes(self, dn, changes):
        self.writes.append((dn, changes))


@pytest.fixture
def editor(monkeypatch, tmp_path):
    from app.services import user_editor_service as module
    from app.services.user_editor_service import UserEditorService

    service = UserEditorService()
    monkeypatch.setattr(UserEditorService, "reload_config", lambda self: None)
    monkeypatch.setattr(UserEditorService, "_editor_enabled", lambda self: None)
    monkeypatch.setattr(service.audit, "save_job", lambda job: None)
    return service, module


def _run(editor, accounts, ucids, *, dry_run=False):
    service, module = editor
    ad = FakeAdClient(accounts)
    import app.services.banner_email_service as banner_module
    from app.services.user_editor_service import UserEditorService

    class StubBanner:
        def lookup_ucids(self, ids):
            return {str(i).upper(): ucids[str(i).upper()] for i in ids if str(i).upper() in ucids}

    monkey = pytest.MonkeyPatch()
    monkey.setattr(UserEditorService, "_ad_client", lambda self: ad)
    monkey.setattr(banner_module, "BannerEmailService", lambda: StubBanner())
    try:
        job = service.fill_ucids_from_banner(list(accounts), dry_run=dry_run)
    finally:
        monkey.undo()
    return job, ad


def test_an_empty_attribute_is_filled_from_banner(editor):
    job, ad = _run(
        editor,
        {"CN=A": {"extension_attribute3": "200293426", "extension_attribute9": ""}},
        {"200293426": "0A1B2C3DAA"},
    )

    assert job.rows[0]["status"] == "FILLED"
    assert ad.writes == [("CN=A", {"extensionAttribute9": "0A1B2C3DAA"})]


def test_a_dry_run_writes_nothing(editor):
    job, ad = _run(
        editor,
        {"CN=A": {"extension_attribute3": "200293426", "extension_attribute9": ""}},
        {"200293426": "0A1B2C3DAA"},
        dry_run=True,
    )

    assert job.rows[0]["status"] == "DRY_FILL"
    assert job.rows[0]["banner_ucid"] == "0A1B2C3DAA"
    assert ad.writes == []


def test_a_differing_ucid_is_a_conflict_and_is_left_alone(editor):
    # The case worth being careful about: a UCID that disagrees can mean the AD
    # account is matched to the wrong person, and overwriting would bury that.
    job, ad = _run(
        editor,
        {"CN=A": {"extension_attribute3": "200293426", "extension_attribute9": "OLDVALUE"}},
        {"200293426": "0A1B2C3DAA"},
    )

    assert job.rows[0]["status"] == "CONFLICT"
    assert "OLDVALUE" in job.rows[0]["messages"][0]
    assert ad.writes == []


def test_a_matching_ucid_is_left_alone_without_a_write(editor):
    job, ad = _run(
        editor,
        {"CN=A": {"extension_attribute3": "200293426", "extension_attribute9": "0A1B2C3DAA"}},
        {"200293426": "0A1B2C3DAA"},
    )

    assert job.rows[0]["status"] == "NO_CHANGE"
    assert ad.writes == []


def test_an_account_with_no_campus_id_is_skipped(editor):
    job, ad = _run(
        editor,
        {"CN=A": {"extension_attribute3": "", "extension_attribute9": ""}},
        {"200293426": "0A1B2C3DAA"},
    )

    assert job.rows[0]["status"] == "SKIPPED"
    assert ad.writes == []


def test_an_id_banner_does_not_know_is_skipped_not_blanked(editor):
    job, ad = _run(
        editor,
        {"CN=A": {"extension_attribute3": "999999999", "extension_attribute9": ""}},
        {"200293426": "0A1B2C3DAA"},
    )

    assert job.rows[0]["status"] == "SKIPPED"
    assert ad.writes == []
