"""The Banner preflight's grant probes, against a cursor that refuses some DML."""

import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "check_banner_db", Path(__file__).resolve().parents[1] / "scripts" / "check_banner_db.py"
)
check_banner_db = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_banner_db)


class _Connection:
    def __init__(self):
        self.rollbacks = 0
        self.commits = 0

    def rollback(self):
        self.rollbacks += 1

    def commit(self):  # pragma: no cover - a probe must never call this
        self.commits += 1


class _Cursor:
    def __init__(self, refuse=()):
        self.connection = _Connection()
        self.refuse = refuse
        self.executed = []

    def execute(self, statement, binds=None):
        self.executed.append(statement)
        if any(statement.lower().startswith(verb) for verb in self.refuse):
            raise RuntimeError("ORA-01031: insufficient privileges")

    def fetchall(self):
        return []

    def parse(self, statement):  # thin mode: the old probe's dead end
        raise RuntimeError("DPY-3001: not supported in thin mode")


def test_every_grant_present_reports_nothing_missing_and_writes_nothing():
    cursor = _Cursor()
    assert check_banner_db.check_grants(cursor) == []
    assert cursor.connection.commits == 0
    writes = [s for s in cursor.executed if not s.lower().startswith("select")]
    assert writes and all("where 1 = 0" in s for s in writes)
    assert cursor.connection.rollbacks == len(writes)


def test_insert_without_update_is_reported_missing_in_thin_mode():
    cursor = _Cursor(refuse=("update",))
    problems = check_banner_db.check_grants(cursor)
    assert problems and all(label.startswith("update on GOREMAL") for label in problems)
    assert not any(label.startswith("insert") for label in problems)


def test_the_probes_cover_every_column_the_client_writes():
    probes = " ".join(statement for _label, statement in check_banner_db._WRITE_PROBES).lower()
    for column in (
        "goremal_status_ind", "goremal_preferred_ind", "goremal_disp_web_ind",
        "goremal_activity_date", "goremal_user_id", "goremal_data_origin",
        "goremal_email_address", "goremal_emal_code", "goremal_pidm",
    ):
        assert column in probes
