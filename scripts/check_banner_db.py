"""Verify the Banner Oracle connection before anything is posted to GOREMAL.

Reads BANNER_DB_* from .env, connects, and checks each grant Warden needs. With
a Banner ID it also runs a full dry-run — the same code path a live post takes,
stopping short of the DML — so the plan for a real student can be read before
anyone trusts the endpoints.

    python scripts/check_banner_db.py                       # connection + grants
    python scripts/check_banner_db.py 200293426             # + what that ID resolves to
    python scripts/check_banner_db.py 200293426 celeste.brown@mvsu.edu

Runs from anywhere without PYTHONPATH set; PowerShell has no `VAR=value cmd`
prefix, and an operator running a preflight should not have to know that.

Nothing here writes. The dry-run rolls back, and the grant probes are SELECTs
plus INSERT/UPDATE statements that match no row and are rolled back.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# The repo root, so `python scripts/check_banner_db.py` works from a plain shell
# on any platform. Must precede the app imports.
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
# pydantic-settings resolves `env_file=".env"` against the working directory, so
# a preflight run from elsewhere would silently read no settings at all and
# report "unconfigured" on a correctly configured install.
os.chdir(_ROOT)

from app.banner.oracle import BannerOracleClient, BannerOracleError
from app.services.banner_email_service import BannerEmailService


def _print_row(label: str, value: object) -> None:
    print(f"  {label:<26} {value}")


#: The columns BannerOracleClient writes, in statements that match no row.
_WRITE_PROBES = (
    (
        "insert on GOREMAL (new address)",
        "insert into goremal ("
        "goremal_pidm, goremal_emal_code, goremal_email_address, goremal_status_ind, "
        "goremal_preferred_ind, goremal_activity_date, goremal_user_id, "
        "goremal_disp_web_ind, goremal_data_origin) "
        "select goremal_pidm, goremal_emal_code, goremal_email_address, goremal_status_ind, "
        "goremal_preferred_ind, goremal_activity_date, goremal_user_id, "
        "goremal_disp_web_ind, goremal_data_origin from goremal where 1 = 0",
    ),
    (
        "update on GOREMAL (re-activate an address on file)",
        "update goremal set goremal_status_ind = 'A', goremal_disp_web_ind = 'Y', "
        "goremal_activity_date = sysdate, goremal_user_id = substr(user, 1, 30), "
        "goremal_data_origin = 'Banner' where 1 = 0",
    ),
    (
        "update on GOREMAL (end the previous address)",
        "update goremal set goremal_status_ind = 'I', goremal_preferred_ind = 'N', "
        "goremal_activity_date = sysdate, goremal_user_id = substr(user, 1, 30) "
        "where 1 = 0",
    ),
)


def check_grants(cursor) -> list[str]:
    """Probe each privilege separately so a failure names the missing grant."""
    problems: list[str] = []

    probes = [
        ("select on SPRIDEN", "select count(*) from spriden where 1 = 0"),
        ("select on GOREMAL", "select count(*) from goremal where 1 = 0"),
    ]
    for label, statement in probes:
        try:
            cursor.execute(statement)
            cursor.fetchall()
            print(f"  OK      {label}")
        except Exception as exc:
            problems.append(label)
            print(f"  MISSING {label}: {str(exc).strip().splitlines()[0]}")

    # INSERT and UPDATE are checked by *running* them against no rows and rolling
    # back. Oracle checks the privilege before it looks for rows, so a missing
    # grant raises ORA-01031 while a granted one changes nothing. This used to be
    # a parse, which thin mode (the default driver mode) cannot do — so it read
    # UNKNOWN, and an account with INSERT but not UPDATE went unnoticed until a
    # live post had an old address to end. Each probe names every column the real
    # statement writes, so a grant limited to some columns fails here too.
    for label, statement in _WRITE_PROBES:
        try:
            cursor.execute(statement)
            print(f"  OK      {label}")
        except Exception as exc:
            first = str(exc).strip().splitlines()[0]
            problems.append(label)
            print(f"  MISSING {label}: {first}")
        finally:
            try:
                cursor.connection.rollback()
            except Exception:  # noqa: BLE001 - a probe wrote nothing to undo
                pass
    return problems


# The driver's own message names the failure precisely; these add the next move,
# which is otherwise a search away and different for each one.
_HINTS = {
    "DPY-6001": (
        "The listener is up and answering — only the service name is wrong.\n"
        "  Ask the DBA for the service name, or run `lsnrctl services` on the database\n"
        "  host, or read it from a client that already connects (tnsnames.ora).\n"
        "  If the name you have is a SID rather than a service, BANNER_DB_DSN takes a\n"
        "  full descriptor instead of host:port/service:\n"
        "    BANNER_DB_DSN=(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=<host>)(PORT=1521))(CONNECT_DATA=(SID=<sid>)))"
    ),
    "DPY-6005": (
        "Nothing answered on that host and port. Check the host and port in\n"
        "  BANNER_DB_DSN, and that a firewall between this server and the database\n"
        "  allows the connection."
    ),
    "ORA-01017": (
        "The database was reached; the username or password is wrong.\n"
        "  Note that an Oracle password set with quotes is case-sensitive."
    ),
    "ORA-28000": "The account is locked. The DBA has to unlock it.",
    "ORA-28001": "The password has expired. The DBA has to reset it.",
}


def _connection_hint(message: str) -> str:
    # DPY-6005 wraps the specific cause, so prefer the more precise code.
    for code in ("DPY-6001", "ORA-01017", "ORA-28000", "ORA-28001", "DPY-6005"):
        if code in message:
            return f"{code}: {_HINTS[code]}"
    return ""


def main() -> int:
    service = BannerEmailService()
    backend = service.backend()

    print(f"Backend:               {backend}")
    if backend != "oracle":
        print()
        print("Warden is not configured for the direct Oracle path.")
        print("Set BANNER_DB_DSN, BANNER_DB_USER, BANNER_DB_PASSWORD and")
        print("BANNER_DB_EMAIL_CODE in .env. See docs/BANNER-DIRECT-DB.md.")
        return 2

    config = service._oracle_config()
    _print_row("DSN", config.dsn)
    _print_row("User", config.user)
    _print_row("Email code", config.email_type_code)
    _print_row("Preferred / web / origin", f"{config.preferred_ind} / {config.disp_web_ind} / {config.data_origin}")
    _print_row("End other rows", config.deactivate_other_rows)
    _print_row("Allowed domains", ", ".join(sorted(service.allowed_domains)) or "(none configured)")

    client = BannerOracleClient(config)
    try:
        connection = client._connect()
    except BannerOracleError as exc:
        print(f"\nConnection FAILED: {exc}")
        hint = _connection_hint(str(exc))
        if hint:
            print(f"\n{hint}")
        return 2

    try:
        cursor = connection.cursor()
        cursor.execute(
            "select user, sys_context('userenv', 'db_name'), "
            "to_char(sysdate, 'YYYY-MM-DD HH24:MI:SS') from dual"
        )
        oracle_user, db_name, now = cursor.fetchall()[0]
        print(f"\nConnected to {db_name} as {oracle_user} at {now}")
        print("GOREMAL_USER_ID on every row Warden writes will read:", str(oracle_user)[:30])

        print("\nPrivileges Warden needs:")
        problems = check_grants(cursor)
        cursor.close()
    finally:
        connection.close()

    student_id = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    if student_id:
        email = sys.argv[2].strip() if len(sys.argv) > 2 else "preflight@example.invalid"
        print(f"\nDry-run for Banner ID {student_id} -> {email}:")
        try:
            result = client.update_student_email(
                student_id=student_id,
                email_address=email,
                dry_run=True,
                requested_by="check_banner_db.py",
                request_id="preflight",
            )
        except BannerOracleError as exc:
            print(f"  FAILED: {exc}")
            return 1
        _print_row("PIDM", result["pidm"])
        _print_row("Action", result["action"])
        _print_row("Current address", result["old_email"] or "(none on this code)")
        _print_row("Would become", result["new_email"])
        _print_row("Superseded", ", ".join(result["superseded_emails"]) or "(none)")
        print(f"  {result['message']}")

        existing = result["existing_rows"]
        print(f"\n  Every GOREMAL row this person has today ({len(existing)}):")
        if not existing:
            print("    (none)")
        for row in sorted(existing, key=lambda item: (item["email_code"], item["email_address"])):
            flags = f"status {row['status_ind'] or '?'}, preferred {row['preferred_ind'] or '?'}"
            print(f"    {row['email_code']:<6} {row['email_address']:<44} {flags}")

        # The UCID source, checked the same way and for the same reason: the
        # table it lives in is a local decision, and a wrong one here would fill
        # extensionAttribute9 with the wrong value on every account at once.
        table, column, _ = config.ucid_source()
        print(f"\nUCID lookup ({table}.{column}):")
        try:
            found = client.fetch_ucids([student_id])
        except BannerOracleError as exc:
            print(f"  FAILED: {exc}")
            print("  Set BANNER_DB_UCID_TABLE / _COLUMN / _PIDM_COLUMN in .env to the")
            print("  table your instance keeps the UCID in, then run this again.")
            return 1
        if found:
            _print_row("UCID", found[student_id.strip().upper()])
            print("  Check this against the student's UCID before filling anything from it.")
        else:
            print("  (no UCID on file for this ID — or the configured table is not the right one)")

    if problems:
        print(f"\n{len(problems)} grant(s) missing — see docs/BANNER-DIRECT-DB.md for the GRANT statements.")
        return 1
    print("\nBanner Oracle access looks correct.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
