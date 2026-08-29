"""Exporting the browsed directory as CSV.

The grid pages at a hundred rows and holds only the page it is showing, so the
useful export is the one the operator cannot assemble themselves: every account
the current filters match, in the columns on screen.
"""

from __future__ import annotations

import csv
import io
from unittest.mock import MagicMock

import pytest

from app.security.permissions import (
    COMMITTING_ROUTES,
    DEFAULT_ROLE_PERMISSIONS,
    ROLE_ADMIN,
    ROLE_OBSERVER,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    USER_BROWSE,
    USER_EXPORT,
)
from app.services.directory_service import EXPORT_COLUMNS, DirectoryService, _csv_value

ROUTE = ("GET", "/api/ad/users/directory/export")


def _row(name: str, *, enabled: bool = True, **extra) -> dict:
    row = {
        "display_name": name,
        "sam_account_name": name.lower().replace(" ", "."),
        "mail": f"{name.lower().replace(' ', '.')}@mvsu.edu",
        "user_principal_name": f"{name.lower().replace(' ', '.')}@mvsu.edu",
        "extension_attribute3": "201247742",
        "user_type": "student",
        "ou": "OU=process,DC=mvsu,DC=edu",
        "enabled": enabled,
        "last_sign_in": "2026-08-01T09:00:00+00:00",
        "when_created": "2024-08-01T09:00:00+00:00",
        "distinguished_name": f"CN={name},OU=process,DC=mvsu,DC=edu",
    }
    row.update(extra)
    return row


def _service(pages: list[list[dict]], total: int) -> DirectoryService:
    """A service whose `list_users` hands back the given pages in order."""
    service = DirectoryService.__new__(DirectoryService)
    calls = iter(pages)
    service.list_users = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda **kw: {"rows": next(calls, []), "total": total}
    )
    return service


def _parse(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


# ---------------------------------------------------------------------------
# the file
# ---------------------------------------------------------------------------


def test_the_header_is_the_columns_the_grid_shows() -> None:
    csv_text = _service([[_row("Ashley Kingsbury")]], 1).export_csv()
    assert _parse(csv_text)[0] == [label for _, label in EXPORT_COLUMNS]


def test_every_matching_row_is_written() -> None:
    rows = [_row(f"User {n}") for n in range(3)]
    csv_text = _service([rows], 3).export_csv()
    assert len(_parse(csv_text)) == 4  # header + three


def test_the_export_is_not_capped_at_one_page() -> None:
    """The whole point. `list_users` pages at MAX_LIMIT; the file must not."""
    first = [_row(f"User {n}") for n in range(500)]
    second = [_row(f"User {n}") for n in range(500, 750)]
    service = _service([first, second], 750)

    assert len(_parse(service.export_csv())) == 751
    assert service.list_users.call_count == 2


def test_a_set_that_shrinks_mid_export_stops_rather_than_spinning() -> None:
    """The scan cache can expire between pages; a hung worker is worse."""
    service = _service([[_row("Only One")], []], 900)
    assert len(_parse(service.export_csv())) == 2


def test_the_export_never_forces_a_rescan() -> None:
    """A download must not put a full LDAP sweep behind a button."""
    service = _service([[_row("Ashley Kingsbury")]], 1)
    service.export_csv()
    assert service.list_users.call_args.kwargs["refresh"] is False


def test_the_filters_reach_the_scan() -> None:
    service = _service([[]], 0)
    service.export_csv(sort="mail", order="desc", include_excluded_ous=True)
    kwargs = service.list_users.call_args.kwargs
    assert kwargs["sort"] == "mail"
    assert kwargs["order"] == "desc"
    assert kwargs["include_excluded_ous"] is True


# ---------------------------------------------------------------------------
# cells a spreadsheet has to read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [(True, "Yes"), (False, "No"), (None, ""), ("", ""), ("text", "text"), (7, "7")],
)
def test_a_cell_is_written_for_a_spreadsheet_not_a_parser(value, expected) -> None:
    assert _csv_value(value) == expected


def test_enabled_reads_as_yes_and_no_rather_than_python() -> None:
    csv_text = _service([[_row("A", enabled=False)]], 1).export_csv()
    header, row = _parse(csv_text)[0], _parse(csv_text)[1]
    assert row[header.index("Enabled")] == "No"


def test_a_comma_in_a_value_does_not_break_the_row() -> None:
    """The DN is full of them."""
    csv_text = _service([[_row("Ashley Kingsbury")]], 1).export_csv()
    parsed = _parse(csv_text)
    assert parsed[1][-1] == "CN=Ashley Kingsbury,OU=process,DC=mvsu,DC=edu"


def test_a_formula_looking_value_is_still_written_as_text() -> None:
    """Whatever AD holds is what the file says; csv quoting keeps it one cell."""
    csv_text = _service([[_row("A", display_name="=1+1")]], 1).export_csv()
    assert _parse(csv_text)[1][0] == "=1+1"


# ---------------------------------------------------------------------------
# who may do it
# ---------------------------------------------------------------------------


def test_the_export_is_its_own_permission() -> None:
    """Paging a grid and taking the whole directory away are different asks."""
    assert ROUTE_PERMISSIONS[ROUTE] == USER_EXPORT
    assert USER_EXPORT != USER_BROWSE


def test_a_reader_may_browse_but_not_export() -> None:
    assert USER_BROWSE in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
    assert USER_EXPORT not in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]


def test_the_observer_cannot_export_either() -> None:
    """It has no preview, so the training role must not hold it."""
    assert USER_EXPORT not in DEFAULT_ROLE_PERMISSIONS[ROLE_OBSERVER]


def test_an_operator_and_an_admin_may() -> None:
    assert USER_EXPORT in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert USER_EXPORT in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]


def test_the_route_is_recorded_as_having_no_preview() -> None:
    assert ROUTE in COMMITTING_ROUTES
    assert "out of the building" in COMMITTING_ROUTES[ROUTE]
