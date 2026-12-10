"""Direct Oracle path for writing a student's institutional email into Banner.

This is the second of two backends behind `BannerEmailService`. The first,
`app/banner/client.py`, posts to an ORDS endpoint the DBA has to build; it stayed
blocked on that work for months. This one is what the DBA actually handed us:
permission to write `GOREMAL` ourselves from a dedicated Oracle account, keyed on
`SPRIDEN_ID` — the same ID number already carried on every Argos export row.

The reference statement we were given is:

    insert into goremal(GOREMAL_PIDM, GOREMAL_EMAL_CODE, GOREMAL_EMAIL_ADDRESS,
                        GOREMAL_STATUS_IND, GOREMAL_PREFERRED_IND,
                        GOREMAL_ACTIVITY_DATE, GOREMAL_USER_ID,
                        GOREMAL_DISP_WEB_IND, GOREMAL_DATA_ORIGIN)
    select spriden_pidm, 'SCH', '<address>', 'A', 'Y', sysdate, USER, 'Y', 'Banner'
      from spriden
     where spriden_change_ind is NULL and spriden_ID = '<id>'

What runs below is that statement with three differences, each deliberate:

* Every value is a bind variable. An email address or ID pasted from a
  spreadsheet must never be able to close a quote and become SQL.
* The PIDM is resolved and checked first, in its own query. The `select ... from
  spriden` form silently inserts zero rows for an unknown ID and reports success;
  we would rather say "no active Banner person with that ID".
* An address already on file for that email code is updated rather than inserted.
  `GOREMAL` is uniquely indexed on (PIDM, code, address), so a re-run of the raw
  insert raises ORA-00001 instead of being the no-op an operator expects.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Protocol

#: A bare Oracle identifier. Table and column names cannot be bind variables, so
#: the configured ones are pattern-checked before they are ever interpolated —
#: this is the only place in this module where a value reaches SQL as text, and
#: it is settings-derived rather than operator-derived.
_IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,29}$")

#: Oracle refuses an IN list longer than this, so lookups are chunked.
_MAX_IN_LIST = 1000

# Banner's own column widths; a value longer than these is rejected here rather
# than truncated by Oracle or bounced back as a driver error.
MAX_EMAIL_LENGTH = 128
MAX_USER_ID_LENGTH = 30


@dataclass(frozen=True)
class BannerOracleConfig:
    dsn: str
    user: str
    password: str
    # GOREMAL_EMAL_CODE. 'SCH' at MVSU; there is no safe default, so the service
    # requires it to be set explicitly.
    email_type_code: str
    # GOREMAL_PREFERRED_IND, written on a row Warden *inserts* and nowhere else.
    #
    # 'N' by default, and the default is the point: which address a person
    # prefers is their business and Banner's, not something a mail-address sync
    # should decide. Warden never re-flags a row already on file and never
    # clears the flag from another code, so posting SCH leaves whatever FA or
    # CAMP arrangement the person already had exactly as it was.
    #
    # Setting 'Y' only works on a person with no preferred address already:
    # Banner allows one per person, and Warden will not take the flag off the
    # row that holds it.
    preferred_ind: str = "N"
    # GOREMAL_DISP_WEB_IND and GOREMAL_DATA_ORIGIN from the reference statement.
    disp_web_ind: str = "Y"
    data_origin: str = "Banner"
    # Rows carrying the same email code but a different address are marked
    # inactive, so the code resolves to exactly one active address afterwards.
    deactivate_other_rows: bool = True

    # Where Banner keeps the UCID, for reading it back into AD's
    # extensionAttribute9. The defaults are Ellucian's UDC identifier map
    # (GOBUMAP), which is where a GUID-shaped UCID normally lives — but this is
    # a local decision, so it is configuration rather than an assumption baked
    # into a query. Read-only: nothing here is ever written.
    ucid_table: str = "GOBUMAP"
    ucid_column: str = "GOBUMAP_UDC_ID"
    ucid_pidm_column: str = "GOBUMAP_PIDM"

    def ucid_source(self) -> tuple[str, str, str]:
        """The validated (table, column, pidm column), or raise."""
        parts = (self.ucid_table, self.ucid_column, self.ucid_pidm_column)
        for value in parts:
            if not _IDENTIFIER_RE.fullmatch(str(value or "").strip()):
                raise BannerOracleError(
                    f"'{value}' is not a valid Oracle identifier. Check BANNER_DB_UCID_* in .env."
                )
        return tuple(str(value).strip().upper() for value in parts)  # type: ignore[return-value]


class BannerOracleError(RuntimeError):
    def __init__(self, message: str, *, oracle_code: str = "") -> None:
        super().__init__(message)
        self.oracle_code = oracle_code


class _Connection(Protocol):  # the slice of a DB-API connection we use
    def cursor(self) -> Any: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...


ConnectionFactory = Callable[[], _Connection]


def _oracledb_connection_factory(config: BannerOracleConfig) -> ConnectionFactory:
    def connect() -> _Connection:
        try:
            import oracledb  # imported lazily: an install with no Banner access never needs it
        except ImportError as exc:  # pragma: no cover - depends on the install
            raise BannerOracleError(
                "The oracledb driver is not installed. Run: pip install oracledb"
            ) from exc

        try:
            return oracledb.connect(user=config.user, password=config.password, dsn=config.dsn)
        except Exception as exc:  # oracledb.Error and anything the driver wraps
            raise BannerOracleError(f"Could not connect to Banner Oracle: {exc}") from exc

    return connect


class BannerOracleClient:
    """Reads SPRIDEN/GOREMAL and writes one student's email row.

    `update_student_email` mirrors `BannerEmailApiClient.update_student_email` —
    same arguments, same result keys — so `BannerEmailService` can hold either
    backend without knowing which one it has.
    """

    def __init__(
        self,
        config: BannerOracleConfig,
        *,
        connection_factory: ConnectionFactory | None = None,
    ) -> None:
        self.config = config
        self._connect = connection_factory or _oracledb_connection_factory(config)

    # --- reads -----------------------------------------------------------

    @staticmethod
    def _resolve_pidm(cursor: Any, student_id: str) -> int:
        # spriden_change_ind is null selects the current name/ID record; the
        # non-null rows are superseded history and must not be matched.
        cursor.execute(
            "select distinct spriden_pidm from spriden "
            "where spriden_change_ind is null and spriden_id = :student_id",
            {"student_id": student_id},
        )
        rows = cursor.fetchall()
        if not rows:
            raise BannerOracleError(f"No active Banner person has ID {student_id}.")
        if len(rows) > 1:
            raise BannerOracleError(
                f"Banner ID {student_id} resolves to {len(rows)} PIDMs; a person must be "
                "picked by hand before this ID can be posted."
            )
        return int(rows[0][0])

    def _existing_rows(self, cursor: Any, pidm: int) -> list[dict[str, Any]]:
        cursor.execute(
            "select goremal_emal_code, goremal_email_address, goremal_status_ind, "
            "goremal_preferred_ind from goremal where goremal_pidm = :pidm",
            {"pidm": pidm},
        )
        return [
            {
                "email_code": str(row[0] or "").strip().upper(),
                "email_address": str(row[1] or "").strip(),
                "status_ind": str(row[2] or "").strip().upper(),
                "preferred_ind": str(row[3] or "").strip().upper(),
            }
            for row in cursor.fetchall()
        ]

    def fetch_ucids(self, student_ids: Iterable[str]) -> dict[str, str]:
        """Campus ID -> UCID, for the IDs Banner knows.

        Read-only, and the reason this exists: Banner already holds a UCID for
        every person, so an account missing `extensionAttribute9` can be filled
        from the system of record rather than from a spreadsheet someone
        assembled by hand.

        An ID Banner has no UCID for is simply absent from the result. The
        caller reports that as "nothing to fill" rather than writing a blank,
        because an empty attribute and a wrong one are not the same mistake.
        """
        table, column, pidm_column = self.config.ucid_source()
        wanted = [str(value).strip().upper() for value in student_ids if str(value or "").strip()]
        if not wanted:
            return {}

        found: dict[str, str] = {}
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                for start in range(0, len(wanted), _MAX_IN_LIST):
                    chunk = wanted[start : start + _MAX_IN_LIST]
                    binds = {f"id{index}": value for index, value in enumerate(chunk)}
                    placeholders = ", ".join(f":{name}" for name in binds)
                    # The identifiers are interpolated after `ucid_source`
                    # validates them; every ID is still a bind variable.
                    cursor.execute(
                        f"select spriden_id, u.{column} "
                        f"from spriden join {table} u on u.{pidm_column} = spriden_pidm "
                        "where spriden_change_ind is null "
                        f"and upper(spriden_id) in ({placeholders})",
                        binds,
                    )
                    for row in cursor.fetchall():
                        campus_id = str(row[0] or "").strip().upper()
                        ucid = str(row[1] or "").strip()
                        if campus_id and ucid:
                            found[campus_id] = ucid
            finally:
                _quietly(cursor.close)
        except BannerOracleError:
            raise
        except Exception as exc:
            raise BannerOracleError(f"Banner UCID lookup failed: {exc}") from exc
        finally:
            _quietly(connection.close)
        return found

    def fetch_personal_emails(
        self, student_ids: Iterable[str], codes: Iterable[str]
    ) -> dict[str, list[tuple[str, str]]]:
        """Campus ID -> [(email code, address)] from GOREMAL, best first.

        Read-only. Only *active* rows (`goremal_status_ind = 'A'`) whose code is
        one of `codes` are returned, ordered by the position of the code in
        `codes` — HOM1 before HOM2 — then a preferred row before a
        non-preferred one, then the most recently changed. An ID with no such
        row is absent, which the caller reports as "Banner has none" rather
        than as a failure.
        """
        order = [str(code or "").strip().upper() for code in codes if str(code or "").strip()]
        wanted = sorted({str(value).strip().upper() for value in student_ids if str(value or "").strip()})
        if not order or not wanted:
            return {}
        rank = {code: index for index, code in enumerate(order)}

        rows: dict[str, list[tuple[int, int, str, str, str]]] = {}
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                code_binds = {f"code{index}": code for index, code in enumerate(order)}
                code_placeholders = ", ".join(f":{name}" for name in code_binds)
                for start in range(0, len(wanted), _MAX_IN_LIST):
                    chunk = wanted[start : start + _MAX_IN_LIST]
                    id_binds = {f"id{index}": value for index, value in enumerate(chunk)}
                    id_placeholders = ", ".join(f":{name}" for name in id_binds)
                    cursor.execute(
                        "select spriden_id, goremal_emal_code, goremal_email_address, "
                        "goremal_preferred_ind, to_char(goremal_activity_date, 'YYYYMMDDHH24MISS') "
                        "from spriden join goremal on goremal_pidm = spriden_pidm "
                        "where spriden_change_ind is null "
                        "and goremal_status_ind = 'A' "
                        f"and upper(goremal_emal_code) in ({code_placeholders}) "
                        f"and upper(spriden_id) in ({id_placeholders})",
                        {**code_binds, **id_binds},
                    )
                    for row in cursor.fetchall():
                        campus_id = str(row[0] or "").strip().upper()
                        code = str(row[1] or "").strip().upper()
                        address = str(row[2] or "").strip()
                        if not campus_id or not address or code not in rank:
                            continue
                        preferred = 0 if str(row[3] or "").strip().upper() == "Y" else 1
                        changed = str(row[4] or "")
                        rows.setdefault(campus_id, []).append((rank[code], preferred, changed, code, address))
            finally:
                _quietly(cursor.close)
        except BannerOracleError:
            raise
        except Exception as exc:
            raise BannerOracleError(f"Banner personal email lookup failed: {exc}") from exc
        finally:
            _quietly(connection.close)

        found: dict[str, list[tuple[str, str]]] = {}
        for campus_id, items in rows.items():
            # Code order, then preferred first, then newest change first
            # (two stable sorts: the second keeps the first's order on ties).
            items.sort(key=lambda item: item[2], reverse=True)
            items.sort(key=lambda item: (item[0], item[1]))
            seen: set[str] = set()
            ordered: list[tuple[str, str]] = []
            for _rank, _preferred, _changed, code, address in items:
                key = address.casefold()
                if key not in seen:
                    seen.add(key)
                    ordered.append((code, address))
            found[campus_id] = ordered
        return found

    # --- writes ----------------------------------------------------------

    def _execute_checked(
        self,
        cursor: Any,
        statement: str,
        binds: dict[str, Any],
        *,
        expected: int,
        what: str,
    ) -> None:
        """Run one statement and make the database confirm how many rows it hit.

        Every statement here is bounded to a single PIDM, so none can reach
        another person. Within that person the counts are still worth proving
        rather than assuming, for two reasons.

        The first is a real ambiguity: the target-row UPDATE matches on
        `upper(address)`, but GOREMAL's unique index is on the raw column, so a
        person carrying both `A.Name@` and `a.name@` under one code has two rows
        where this code expects one. Decades of hand-entered data is where that
        turns up.

        The second is concurrency. The plan comes from a read taken moments
        earlier with no lock held, so another session can change GOREMAL in
        between. A count that no longer matches the plan means the plan no
        longer describes the database — which is exactly when to stop, not to
        write anyway. Either way the caller rolls back.
        """
        try:
            cursor.execute(statement, binds)
        except Exception as exc:
            if "ORA-01031" in str(exc):
                raise BannerOracleError(
                    _privilege_message(statement, what, self.config.user),
                    oracle_code="ORA-01031",
                ) from exc
            raise
        affected = getattr(cursor, "rowcount", None)
        # Some drivers report no count; an unknown count is not a wrong one, and
        # inventing a failure from it would block writes that are fine.
        if affected is None or affected < 0:
            return
        if affected != expected:
            raise BannerOracleError(
                f"Refusing to commit: {what} affected {affected} Banner row(s) where the "
                f"plan expected {expected}. The row this was computed against is not the "
                "row in Banner now — re-run the dry-run and look at the person's rows."
            )

    def _update_row(self, cursor: Any, pidm: int, email_address: str) -> None:
        self._execute_checked(
            cursor,
            "update goremal set goremal_status_ind = 'A', "
            # Deliberately not goremal_preferred_ind: this row is already on
            # file, and reactivating an address is not a statement about which
            # address the person prefers. Whatever the flag says, it survives.
            "goremal_disp_web_ind = :disp_web_ind, "
            "goremal_activity_date = sysdate, "
            "goremal_user_id = substr(user, 1, 30), "
            "goremal_data_origin = :data_origin "
            "where goremal_pidm = :pidm and goremal_emal_code = :email_code "
            "and upper(goremal_email_address) = upper(:email_address)",
            {
                "disp_web_ind": self.config.disp_web_ind,
                "data_origin": self.config.data_origin,
                "pidm": pidm,
                "email_code": self.config.email_type_code,
                "email_address": email_address,
            },
            expected=1,
            what="the address update",
        )

    def _insert_row(self, cursor: Any, pidm: int, email_address: str) -> None:
        self._execute_checked(
            cursor,
            "insert into goremal ("
            "goremal_pidm, goremal_emal_code, goremal_email_address, goremal_status_ind, "
            "goremal_preferred_ind, goremal_activity_date, goremal_user_id, "
            "goremal_disp_web_ind, goremal_data_origin) "
            "values (:pidm, :email_code, :email_address, 'A', :preferred_ind, sysdate, "
            "substr(user, 1, 30), :disp_web_ind, :data_origin)",
            {
                "pidm": pidm,
                "email_code": self.config.email_type_code,
                "email_address": email_address,
                "preferred_ind": self.config.preferred_ind,
                "disp_web_ind": self.config.disp_web_ind,
                "data_origin": self.config.data_origin,
            },
            expected=1,
            what="the new address row",
        )

    def _deactivate_other_rows(
        self, cursor: Any, pidm: int, email_address: str, *, expected: int
    ) -> None:
        self._execute_checked(
            cursor,
            "update goremal set goremal_status_ind = 'I', goremal_preferred_ind = 'N', "
            "goremal_activity_date = sysdate, goremal_user_id = substr(user, 1, 30) "
            "where goremal_pidm = :pidm and goremal_emal_code = :email_code "
            "and upper(goremal_email_address) <> upper(:email_address) "
            "and nvl(goremal_status_ind, 'A') <> 'I'",
            {
                "pidm": pidm,
                "email_code": self.config.email_type_code,
                "email_address": email_address,
            },
            expected=expected,
            what="ending the previous address(es)",
        )

    # --- the operation ---------------------------------------------------

    def update_student_email(
        self,
        *,
        student_id: str,
        email_address: str,
        dry_run: bool,
        requested_by: str,
        request_id: str,
    ) -> dict[str, Any]:
        if len(email_address) > MAX_EMAIL_LENGTH:
            raise BannerOracleError(
                f"Email address is longer than Banner's {MAX_EMAIL_LENGTH}-character column."
            )

        email_code = self.config.email_type_code
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                pidm = self._resolve_pidm(cursor, student_id)
                rows = self._existing_rows(cursor, pidm)

                same_code = [row for row in rows if row["email_code"] == email_code]
                match = next(
                    (
                        row
                        for row in same_code
                        if row["email_address"].lower() == email_address.lower()
                    ),
                    None,
                )
                superseded = [
                    row["email_address"]
                    for row in same_code
                    if row["email_address"].lower() != email_address.lower()
                    and row["status_ind"] != "I"
                ]
                old_email = superseded[0] if superseded else (match or {}).get("email_address", "")
                # With deactivation off the post is a lone INSERT: the earlier
                # addresses stay active beside the new one. They are reported as
                # kept rather than superseded, so nothing promises to end them.
                kept_active: list[str] = []
                if not self.config.deactivate_other_rows:
                    kept_active, superseded = superseded, []

                if match is None:
                    action = "INSERT"
                    changed = True
                elif match["status_ind"] == "A" and not superseded:
                    action = "NO_CHANGE"
                    changed = False
                else:
                    action = "UPDATE"
                    changed = True

                if dry_run or not changed:
                    connection.rollback()
                else:
                    # Nothing here reaches another email code. A student with
                    # an FA or CAMP address keeps it, keeps it active, and keeps
                    # whatever preferred arrangement they had — posting a school
                    # address is not a statement about which one they prefer.
                    if action == "INSERT":
                        self._insert_row(cursor, pidm, email_address)
                    else:
                        self._update_row(cursor, pidm, email_address)
                    if self.config.deactivate_other_rows and superseded:
                        self._deactivate_other_rows(
                            cursor, pidm, email_address, expected=len(superseded)
                        )
                    connection.commit()

                if dry_run:
                    status = "DRY_RUN"
                elif changed:
                    status = "UPDATED"
                else:
                    status = "NO_CHANGE"

                return {
                    "status": status,
                    "action": action,
                    "student_id": student_id,
                    "pidm": pidm,
                    "email_type": email_code,
                    "old_email": old_email,
                    "new_email": email_address,
                    "email_address": email_address,
                    "changed": changed,
                    "request_id": request_id,
                    "requested_by": requested_by,
                    "superseded_emails": superseded,
                    "kept_active_emails": kept_active,
                    "existing_rows": rows,
                    "message": _plan_message(action, dry_run, email_code, superseded, kept_active),
                }
            finally:
                _quietly(cursor.close)
        except BannerOracleError:
            _quietly(connection.rollback)
            raise
        except Exception as exc:
            _quietly(connection.rollback)
            raise BannerOracleError(f"Banner Oracle write failed: {exc}") from exc
        finally:
            _quietly(connection.close)


def _privilege_message(statement: str, what: str, account: str) -> str:
    """Name the refused statement and the grant that would allow it.

    A bare ORA-01031 reads as "Banner is broken", and the dry run passing beside
    it makes that worse: a dry run only reads, so it cannot see a missing write
    grant. The common shape is an account granted INSERT but not UPDATE — every
    student with no address on the code posts fine (one INSERT), and every
    student who already has one fails, because ending the old row is an UPDATE.
    """
    verb = (statement.strip().split(None, 1) or ["write"])[0].upper()
    who = account or "the Banner account"
    return (
        f"Banner refused {what}: the Oracle account {who} has no {verb} privilege on "
        f"GOREMAL (ORA-01031). Nothing was written — the whole post was rolled back. "
        f"A dry run only reads, so it cannot catch this. The DBA needs to run: "
        f"grant select, insert, update on general.goremal to {who}; "
        f"then run scripts/check_banner_db.py to confirm."
    )


def _plan_message(
    action: str,
    dry_run: bool,
    email_code: str,
    superseded: list[str],
    kept_active: list[str] = (),
) -> str:
    if action == "NO_CHANGE":
        return f"Banner already carries this address as the active {email_code} email."
    verb = "would add" if dry_run else "added"
    if action == "UPDATE":
        verb = "would reactivate" if dry_run else "reactivated"
    message = f"Warden {verb} the {email_code} email row."
    if superseded:
        ended = "would be" if dry_run else "was"
        message += f" The previous {email_code} address ({', '.join(superseded)}) {ended} made inactive."
    if kept_active:
        message += (
            f" The earlier {email_code} address ({', '.join(kept_active)}) stays active beside it"
            " — nothing on file is changed."
        )
    if dry_run:
        message += " No Banner data was changed."
    return message


def _quietly(action: Callable[[], Any]) -> None:
    try:
        action()
    except Exception:  # a failed rollback/close must not mask the real error
        pass
