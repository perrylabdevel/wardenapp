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
    """Answers the two reads and reports a row count for each write.

    The counts are modelled rather than stubbed, against the same `goremal`
    fixture the reads come from, so the client's row-count guard is exercised by
    every test instead of being skipped as "driver reported nothing".
    """

    def __init__(self, connection):
        self.connection = connection
        self.rowcount = -1

    def execute(self, statement, binds=None):
        binds = dict(binds or {})
        normalized = " ".join(statement.split())
        self.connection.statements.append((normalized, binds))
        lowered = normalized.lower()
        if "from spriden" in lowered:
            self._rows = self.connection.spriden
            self.rowcount = -1
            return
        if lowered.startswith("select") and "from goremal" in lowered:
            self._rows = self.connection.goremal
            self.rowcount = -1
            return

        self._rows = []
        override = self.connection.force_rowcount
        self.rowcount = override if override is not None else self._modelled_rowcount(lowered, binds)

    def _modelled_rowcount(self, lowered, binds):
        code = str(binds.get("email_code", "")).upper()
        address = str(binds.get("email_address", "")).lower()
        rows = [
            {
                "code": str(row[0] or "").upper(),
                "address": str(row[1] or "").lower(),
                "status": str(row[2] or "").upper(),
                "preferred": str(row[3] or "").upper(),
            }
            for row in self.connection.goremal
        ]
        if lowered.startswith("insert"):
            return 1
        if "goremal_status_ind = 'i'" in lowered:
            return len([
                r for r in rows
                if r["code"] == code and r["address"] != address and r["status"] != "I"
            ])
        if "goremal_preferred_ind = 'n'" in lowered and "not (" in lowered:
            return len([
                r for r in rows
                if r["preferred"] == "Y" and not (r["code"] == code and r["address"] == address)
            ])
        # The target-row update, matched the way the client matches it.
        return len([r for r in rows if r["code"] == code and r["address"] == address])

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConnection:
    def __init__(self, spriden, goremal, force_rowcount=None):
        self.spriden = spriden
        self.goremal = goremal
        # None means "model it"; set a number to simulate a database that
        # disagrees with the plan, or -1 for a driver that reports nothing.
        self.force_rowcount = force_rowcount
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


def build(spriden=((123456,),), goremal=(), force_rowcount=None):
    connection = FakeConnection(list(spriden), list(goremal), force_rowcount=force_rowcount)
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
    assert insert[1]["preferred_ind"] == "N"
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


def test_a_write_that_hits_more_rows_than_planned_is_rolled_back():
    # The target-row update matches on upper(address) while GOREMAL's unique
    # index is on the raw column, so a person carrying two case variants of one
    # address under one code has two rows where the plan assumed one. Whatever
    # the cause, a count that disagrees with the plan means the plan no longer
    # describes the database.
    client, connection = build(
        goremal=[("SCH", "celeste.brown@mvsu.edu", "I", "N")],
        force_rowcount=2,
    )

    with pytest.raises(BannerOracleError, match="affected 2 Banner row"):
        client.update_student_email(
            student_id="200293426",
            email_address="celeste.brown@mvsu.edu",
            dry_run=False,
            requested_by="operator@mvsu.edu",
            request_id="req-1",
        )

    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_a_write_that_hits_no_rows_is_rolled_back_too():
    # The mirror case: the row the plan was computed against is gone, so the
    # update quietly changes nothing and would otherwise report success.
    client, connection = build(
        goremal=[("SCH", "celeste.brown@mvsu.edu", "I", "N")],
        force_rowcount=0,
    )

    with pytest.raises(BannerOracleError, match="affected 0 Banner row"):
        client.update_student_email(
            student_id="200293426",
            email_address="celeste.brown@mvsu.edu",
            dry_run=False,
            requested_by="operator@mvsu.edu",
            request_id="req-1",
        )

    assert connection.commits == 0


def test_a_driver_that_reports_no_row_count_still_commits():
    # An unknown count is not a wrong one; inventing a failure from it would
    # block writes that are fine.
    client, connection = build(force_rowcount=-1)

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["status"] == "UPDATED"
    assert connection.commits == 1


def test_ending_several_previous_addresses_expects_all_of_them():
    # The multi-row statements are checked against the plan's count, not against
    # one: two active SCH addresses means two rows ended, and that is correct.
    client, connection = build(
        goremal=[
            ("SCH", "old.one@mvsu.edu", "A", "N"),
            ("SCH", "old.two@mvsu.edu", "A", "N"),
        ],
    )

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert sorted(result["superseded_emails"]) == ["old.one@mvsu.edu", "old.two@mvsu.edu"]
    assert connection.commits == 1
    assert connection.rollbacks == 0


def _statement_kinds(connection):
    """The writes in the order they were sent, named by what they do."""
    kinds = []
    for statement, _ in connection.statements:
        lowered = statement.lower()
        if lowered.startswith("select"):
            continue
        if lowered.startswith("insert"):
            kinds.append("insert")
        elif "goremal_status_ind = 'i'" in lowered:
            kinds.append("deactivate")
        elif "goremal_preferred_ind = 'n'" in lowered and "not (" in lowered:
            kinds.append("clear_preferred")
        else:
            kinds.append("update")
    return kinds


def test_an_address_under_another_code_is_left_completely_alone():
    """A student with an FA address keeps it, and keeps preferring it.

    This is the whole contract with the other email codes. Warden posts a school
    address; which address the person prefers is their business and Banner's,
    and an FA row is a different kind of address rather than an older spelling
    of this one.
    """
    client, connection = build(goremal=[("FA", "aid.office@mvsu.edu", "A", "Y")])

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["status"] == "UPDATED"
    assert result["superseded_emails"] == []
    # Exactly one write, and it is the new row.
    statements = [statement for statement, _ in dml(connection)]
    assert len(statements) == 1
    assert statements[0].lower().startswith("insert into goremal")
    assert connection.commits == 1


def test_the_inserted_row_does_not_claim_the_preferred_flag():
    client, connection = build(goremal=[("FA", "aid.office@mvsu.edu", "A", "Y")])

    client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert dml(connection)[0][1]["preferred_ind"] == "N"


def test_reactivating_a_row_does_not_rewrite_its_preferred_flag():
    # An address already on file being switched back on says nothing about
    # which address the person prefers, so the column is not in the statement.
    client, connection = build(goremal=[("SCH", "celeste.brown@mvsu.edu", "I", "Y")])

    result = client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["action"] == "UPDATE"
    statement, binds = dml(connection)[0]
    assert "goremal_preferred_ind" not in statement.lower()
    assert "preferred_ind" not in binds


def test_a_row_this_post_ends_does_lose_the_flag():
    # The one place the flag is still written: a row Warden is deactivating
    # under its own code. An inactive address must not stay preferred.
    client, connection = build(goremal=[("SCH", "old.name@mvsu.edu", "A", "Y")])

    client.update_student_email(
        student_id="200293426",
        email_address="celeste.brown@mvsu.edu",
        dry_run=False,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    ending = [s for s, _ in dml(connection) if "goremal_status_ind = 'i'" in s.lower()]
    assert len(ending) == 1
    assert "goremal_preferred_ind = 'n'" in ending[0].lower()


class _NoUpdateGrant(FakeConnection):
    """An account granted INSERT on GOREMAL but not UPDATE — the shape seen live."""

    def cursor(self):
        cursor = FakeCursor(self)
        original = cursor.execute

        def execute(statement, binds=None):
            if statement.strip().lower().startswith("update"):
                raise RuntimeError("ORA-01031: insufficient privileges")
            return original(statement, binds)

        cursor.execute = execute
        return cursor


def _no_update_client(goremal):
    connection = _NoUpdateGrant([(123456,)], list(goremal))
    return BannerOracleClient(CONFIG, connection_factory=lambda: connection), connection


def test_a_missing_update_grant_names_the_statement_and_the_grant():
    # A student who already has an SCH address: the new row is an INSERT, but
    # ending the old one is an UPDATE, and that is what the account cannot do.
    client, connection = _no_update_client([("SCH", "old.name@mvsu.edu", "A", "Y")])

    with pytest.raises(BannerOracleError) as caught:
        client.update_student_email(
            student_id="200293426",
            email_address="old.name@students.mvsu.edu",
            dry_run=False,
            requested_by="operator",
            request_id="req-grant",
        )

    message = str(caught.value)
    assert caught.value.oracle_code == "ORA-01031"
    assert "ending the previous address(es)" in message
    assert "no UPDATE privilege" in message
    assert "grant select, insert, update on general.goremal to warden_int" in message
    assert connection.commits == 0
    assert connection.rollbacks >= 1


def test_a_missing_update_grant_does_not_touch_a_first_address():
    # The other half of the report: no address on file is a lone INSERT, which
    # the same account can do. That is why only some students failed.
    client, connection = _no_update_client([])
    result = client.update_student_email(
        student_id="200293426",
        email_address="new.name@students.mvsu.edu",
        dry_run=False,
        requested_by="operator",
        request_id="req-first",
    )
    assert result["status"] == "UPDATED"
    assert connection.commits == 1


def test_insert_only_mode_keeps_the_old_address_and_says_so():
    # BANNER_DB_DEACTIVATE_OTHER_ROWS=false: the DBA's insert-only policy. One
    # INSERT, no UPDATE, and the plan must not promise to end the old row.
    from dataclasses import replace

    connection = FakeConnection([(123456,)], [("SCH", "old.name@mvsu.edu", "A", "Y")])
    client = BannerOracleClient(
        replace(CONFIG, deactivate_other_rows=False), connection_factory=lambda: connection
    )

    preview = client.update_student_email(
        student_id="200293426", email_address="old.name@students.mvsu.edu",
        dry_run=True, requested_by="op", request_id="r1",
    )
    assert preview["superseded_emails"] == []
    assert preview["kept_active_emails"] == ["old.name@mvsu.edu"]
    assert "made inactive" not in preview["message"]
    assert "stays active" in preview["message"]

    client.update_student_email(
        student_id="200293426", email_address="old.name@students.mvsu.edu",
        dry_run=False, requested_by="op", request_id="r2",
    )
    writes = [s.lower() for s, _ in dml(connection)]
    assert len(writes) == 1 and writes[0].startswith("insert into goremal")
    assert connection.commits == 1
