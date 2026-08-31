"""Coverage for the direct Banner (Oracle) write path.

No Oracle here: a small fake cursor answers the two reads and records the DML,
so the tests assert on the statements and binds we would actually send.
"""

import pytest

from app.banner.oracle import BannerOracleClient, BannerOracleConfig, BannerOracleError

CONFIG = BannerOracleConfig(
    dsn="banner-test.mvsu.edu:1521/BANTEST",
    user="warden_int",
    password="secret",
    email_type_code="SCH",
)


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, binds=None):
        binds = dict(binds or {})
        self.connection.statements.append((" ".join(statement.split()), binds))
        lowered = statement.lower()
        if "from spriden" in lowered:
            self._rows = self.connection.spriden
        elif lowered.startswith("select") and "from goremal" in lowered:
            self._rows = self.connection.goremal
        else:
            self._rows = []

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConnection:
    def __init__(self, spriden, goremal):
        self.spriden = spriden
        self.goremal = goremal
        self.statements = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def build(spriden=((123456,),), goremal=()):
    connection = FakeConnection(list(spriden), list(goremal))
    client = BannerOracleClient(CONFIG, connection_factory=lambda: connection)
    return client, connection


def dml(connection):
    return [
        (statement, binds)
        for statement, binds in connection.statements
        if not statement.lower().startswith("select")
    ]


def test_new_address_is_inserted_with_bind_variables():
    client, connection = build()

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["status"] == "UPDATED"
    assert result["action"] == "INSERT"
    assert result["pidm"] == 123456
    assert result["changed"] is True

    lookup = connection.statements[0]
    assert "spriden_change_ind is null" in lookup[0]
    assert lookup[1] == {"student_id": "200293426"}

    insert = dml(connection)[0]
    assert insert[0].lower().startswith("insert into goremal")
    # The address and the ID reach Oracle as binds, never as literal SQL.
    assert insert[1]["email_address"] == "celeste.brown@mvsu.edu"
    assert insert[1]["pidm"] == 123456
    assert insert[1]["email_code"] == "SCH"
    assert insert[1]["preferred_ind"] == "Y"
    assert insert[1]["data_origin"] == "Banner"
    assert connection.commits == 1
    assert connection.closed is True


def test_dry_run_reads_but_writes_nothing():
    client, connection = build()

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=True,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["status"] == "DRY_RUN"
    assert result["action"] == "INSERT"
    assert dml(connection) == []
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_matching_active_row_is_left_alone():
    client, connection = build(goremal=[("SCH", "celeste.brown@mvsu.edu", "A", "Y")])

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["status"] == "NO_CHANGE"
    assert result["changed"] is False
    assert dml(connection) == []
    assert connection.commits == 0


def test_previous_address_under_the_same_code_is_ended():
    client, connection = build(goremal=[("SCH", "old.name@mvsu.edu", "A", "Y")])

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["status"] == "UPDATED"
    assert result["old_email"] == "old.name@mvsu.edu"
    assert result["superseded_emails"] == ["old.name@mvsu.edu"]
    statements = [statement for statement, _ in dml(connection)]
    assert any(statement.lower().startswith("insert into goremal") for statement in statements)
    assert any("goremal_status_ind = 'I'" in statement for statement in statements)
    assert connection.commits == 1


def test_existing_inactive_row_is_reactivated_not_reinserted():
    # GOREMAL is uniquely indexed on (pidm, code, address); a second insert of
    # the same triple would raise ORA-00001.
    client, connection = build(goremal=[("SCH", "celeste.brown@mvsu.edu", "I", "N")])

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["action"] == "UPDATE"
    statements = [statement for statement, _ in dml(connection)]
    assert not any(statement.lower().startswith("insert") for statement in statements)
    assert any(statement.lower().startswith("update goremal set goremal_status_ind = 'a'") for statement in statements)


def test_preferred_flag_is_cleared_on_the_persons_other_rows():
    client, connection = build(goremal=[("CAMP", "campus@mvsu.edu", "A", "Y")])

    client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    statements = [statement for statement, _ in dml(connection)]
    assert any("goremal_preferred_ind = 'N'" in statement and "not (" in statement for statement in statements)


def test_unknown_id_is_an_error_not_a_silent_no_op():
    client, connection = build(spriden=[])

    with pytest.raises(BannerOracleError, match="No active Banner person"):
        client.update_student_email(
            student_id="999999999",
            email_address="celeste.brown@mvsu.edu",
            dry_run=False,
            requested_by="operator@mvsu.edu",
            request_id="req-1",
        )
    assert dml(connection) == []
    assert connection.closed is True


def test_ambiguous_id_refuses_to_guess():
    client, _ = build(spriden=[(1,), (2,)])

    with pytest.raises(BannerOracleError, match="resolves to 2 PIDMs"):
        client.update_student_email(
            student_id="200293426",
            email_address="celeste.brown@mvsu.edu",
            dry_run=False,
            requested_by="operator@mvsu.edu",
            request_id="req-1",
        )


def test_driver_failure_rolls_back_and_is_wrapped():
    client, connection = build()

    def explode(*_args, **_kwargs):
        raise RuntimeError("ORA-00942: table or view does not exist")

    connection.cursor = lambda: type("C", (), {"execute": explode, "close": lambda self: None})()

    with pytest.raises(BannerOracleError, match="ORA-00942"):
        client.update_student_email(
            student_id="200293426",
            email_address="celeste.brown@mvsu.edu",
            dry_run=False,
            requested_by="operator@mvsu.edu",
            request_id="req-1",
        )
    assert connection.rollbacks == 1


def test_dry_run_reports_the_preferred_flag_it_would_move():
    # The person's SCH row is absent but a CAMP row holds preferred today. The
    # write does not otherwise touch CAMP, so an operator reading only
    # `superseded` would not see this coming.
    client, connection = build(goremal=[("CAMP", "campus@mvsu.edu", "A", "Y")])

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=True,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["superseded_emails"] == []
    assert result["preferred_cleared"] == ["CAMP campus@mvsu.edu"]
    assert "preferred flag would move off CAMP campus@mvsu.edu" in result["message"]
    assert dml(connection) == []


def test_no_preferred_flag_to_move_when_the_target_already_holds_it():
    client, _ = build(goremal=[("SCH", "celeste.brown@mvsu.edu", "I", "Y")])

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=True,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["preferred_cleared"] == []


def test_preferred_flag_is_left_alone_when_the_install_does_not_set_it():
    config = BannerOracleConfig(
        dsn="d", user="u", password="p", email_type_code="SCH", preferred_ind="N"
    )
    connection = FakeConnection([(123456,)], [("CAMP", "campus@mvsu.edu", "A", "Y")])
    client = BannerOracleClient(config, connection_factory=lambda: connection)

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["preferred_cleared"] == []
    statements = [statement for statement, _ in dml(connection)]
    assert not any("not (" in statement for statement in statements)


def test_dry_run_reports_every_row_the_person_has():
    client, _ = build(
        goremal=[("CAMP", "campus@mvsu.edu", "A", "Y"), ("SCH", "old@mvsu.edu", "A", "N")]
    )

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=True,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert {row["email_address"] for row in result["existing_rows"]} == {
        "campus@mvsu.edu",
        "old@mvsu.edu",
    }
