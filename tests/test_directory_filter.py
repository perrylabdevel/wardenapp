"""Directory browse — pure row shaping, filtering, sorting, facets."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.ad.user_record import ADUserRecord
from app.transform.directory_filter import (
    DirectoryFilters,
    UserTypeRules,
    build_facets,
    build_rows,
    filter_rows,
    infer_user_type,
    normalize_filters,
    ou_dn_index,
    sort_rows,
    unmatched_pasted_ids,
)

STUDENT_OU = "OU=process,OU=MVSU Students,DC=mvsu,DC=edu"
STAFF_OU = "OU=process,OU=MVSU Employees,DC=mvsu,DC=edu"
RULES = UserTypeRules(student_ou=STUDENT_OU, staff_ou=STAFF_OU)


def _ago(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _user(
    *,
    sam: str = "tjones",
    display: str = "Teresa Jones",
    mail: str = "teresa.jones@mvsu.edu",
    upn: str = "",
    ext3: str = "201247742",
    ext9: str = "UC0099",
    ext1: str = "Student",
    ou_dn: str = STUDENT_OU,
    enabled: bool = True,
    last_logon_days: int | None = 3,
    created_days: int = 400,
) -> ADUserRecord:
    return ADUserRecord(
        dn=f"CN={display},{ou_dn}",
        ou="",
        sam_account_name=sam,
        user_principal_name=upn or mail,
        mail=mail,
        extension_attribute3=ext3,
        extension_attribute9=ext9,
        given_name=display.split(" ")[0],
        surname=display.split(" ")[-1],
        display_name=display,
        enabled=enabled,
        last_logon=None if last_logon_days is None else _ago(last_logon_days),
        when_created=_ago(created_days),
        extension_attribute1=ext1,
    )


# ---------------------------------------------------------------------------
# user type
# ---------------------------------------------------------------------------


def test_user_type_prefers_extension_attribute1() -> None:
    # ext1 wins even when the account sits in the other OU.
    user = _user(ext1="Staff", ou_dn=STUDENT_OU)
    assert infer_user_type(user, RULES) == "staff"


def test_user_type_falls_back_to_ou() -> None:
    assert infer_user_type(_user(ext1="", ou_dn=STAFF_OU), RULES) == "staff"
    assert infer_user_type(_user(ext1="", ou_dn=STUDENT_OU), RULES) == "student"


def test_unknown_user_type_is_other_not_student() -> None:
    """A browse column must not invent a type the way the create form does."""
    user = _user(ext1="", ou_dn="OU=Service,DC=mvsu,DC=edu")
    assert infer_user_type(user, RULES) == "other"


# ---------------------------------------------------------------------------
# filtering
# ---------------------------------------------------------------------------


def test_free_text_matches_partial_student_id() -> None:
    """The gap this view exists to close — LDAP search matches ext3 exactly."""
    rows = build_rows([_user(ext3="201247742"), _user(sam="bsmith", ext3="900112233")], RULES)
    matched = filter_rows(rows, DirectoryFilters(q="20124"))
    assert [row["extension_attribute3"] for row in matched] == ["201247742"]


def test_free_text_is_case_insensitive_across_fields() -> None:
    rows = build_rows([_user(display="Teresa Jones", sam="tjones")], RULES)
    assert len(filter_rows(rows, DirectoryFilters(q="TERESA"))) == 1
    assert len(filter_rows(rows, DirectoryFilters(q="TJON"))) == 1
    assert len(filter_rows(rows, DirectoryFilters(q="nobody"))) == 0


def test_status_filter() -> None:
    rows = build_rows([_user(sam="a", enabled=True), _user(sam="b", enabled=False)], RULES)
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(status="enabled"))] == ["a"]
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(status="disabled"))] == ["b"]
    assert len(filter_rows(rows, DirectoryFilters(status="all"))) == 2


def test_user_type_filter() -> None:
    rows = build_rows([_user(sam="a", ext1="Student"), _user(sam="b", ext1="Staff")], RULES)
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(user_type="staff"))] == ["b"]


def test_ou_filter_matches_the_subtree() -> None:
    rows = build_rows([_user(sam="a", ou_dn=STUDENT_OU), _user(sam="b", ou_dn=STAFF_OU)], RULES)
    matched = filter_rows(rows, DirectoryFilters(ou="OU=MVSU Employees,DC=mvsu,DC=edu"))
    assert [r["sam_account_name"] for r in matched] == ["b"]


def test_stale_filter_includes_accounts_that_never_signed_in() -> None:
    rows = build_rows(
        [
            _user(sam="recent", last_logon_days=5),
            _user(sam="old", last_logon_days=500),
            _user(sam="never", last_logon_days=None),
        ],
        RULES,
    )
    matched = filter_rows(rows, DirectoryFilters(stale_days=365))
    assert sorted(r["sam_account_name"] for r in matched) == ["never", "old"]


def test_missing_filters() -> None:
    rows = build_rows(
        [
            _user(sam="ok"),
            _user(sam="nomail", mail=""),
            _user(sam="noid", ext3=""),
            _user(sam="noucid", ext9=""),
        ],
        RULES,
    )
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(missing="mail"))] == ["nomail"]
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(missing="id"))] == ["noid"]
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(missing="ucid"))] == ["noucid"]


def test_a_whitespace_only_ucid_still_counts_as_missing() -> None:
    # AD hands back a space as readily as an empty attribute, and an account
    # carrying one is exactly as unfilled as one carrying nothing.
    rows = build_rows([_user(sam="blank", ext9="   ")], RULES)
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(missing="ucid"))] == ["blank"]


def test_the_search_box_matches_a_ucid() -> None:
    rows = build_rows([_user(sam="found", ext9="UC12345"), _user(sam="other", ext9="UC99999")], RULES)
    assert [r["sam_account_name"] for r in filter_rows(rows, DirectoryFilters(q="uc123"))] == ["found"]


def test_the_ucid_reaches_the_row() -> None:
    rows = build_rows([_user(ext9="UC12345")], RULES)
    assert rows[0]["extension_attribute9"] == "UC12345"


def test_filters_combine_as_and() -> None:
    rows = build_rows(
        [
            _user(sam="a", ext1="Student", enabled=False),
            _user(sam="b", ext1="Student", enabled=True),
            _user(sam="c", ext1="Staff", enabled=False),
        ],
        RULES,
    )
    matched = filter_rows(rows, DirectoryFilters(user_type="student", status="disabled"))
    assert [r["sam_account_name"] for r in matched] == ["a"]


def test_empty_filter_returns_a_copy_not_the_original_list() -> None:
    rows = build_rows([_user()], RULES)
    matched = filter_rows(rows, DirectoryFilters())
    matched.clear()
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# sorting
# ---------------------------------------------------------------------------


def test_sort_is_case_insensitive() -> None:
    rows = build_rows(
        [_user(sam="a", display="alpha"), _user(sam="b", display="Beta"), _user(sam="c", display="Charlie")],
        RULES,
    )
    assert [r["display_name"] for r in sort_rows(rows, "display_name", "asc")] == ["alpha", "Beta", "Charlie"]


def test_blank_values_sort_last_in_both_directions() -> None:
    rows = build_rows([_user(sam="a", mail=""), _user(sam="b", mail="zed@mvsu.edu")], RULES)
    assert [r["sam_account_name"] for r in sort_rows(rows, "mail", "asc")] == ["b", "a"]
    assert [r["sam_account_name"] for r in sort_rows(rows, "mail", "desc")] == ["b", "a"]


def test_unknown_sort_key_falls_back_to_display_name() -> None:
    rows = build_rows([_user(sam="b", display="Beta"), _user(sam="a", display="Alpha")], RULES)
    assert [r["display_name"] for r in sort_rows(rows, "password", "asc")] == ["Alpha", "Beta"]


# ---------------------------------------------------------------------------
# facets and OU index
# ---------------------------------------------------------------------------


def test_facets_count_by_ou_and_type_ordered_by_frequency() -> None:
    rows = build_rows(
        [_user(sam="a"), _user(sam="b"), _user(sam="c", ext1="Staff", ou_dn=STAFF_OU)],
        RULES,
    )
    facets = build_facets(rows)
    assert facets["user_type"][0] == {"value": "student", "count": 2}
    assert {entry["value"] for entry in facets["ou"]} == {
        "MVSU Students / process",
        "MVSU Employees / process",
    }


def test_ou_index_maps_label_back_to_a_filterable_dn() -> None:
    index = ou_dn_index([_user(ou_dn=STAFF_OU)])
    assert index["MVSU Employees / process"] == STAFF_OU


# ---------------------------------------------------------------------------
# input normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", "bogus", "ENABLED; DROP", None])
def test_unknown_status_normalizes_to_all(value) -> None:
    assert normalize_filters(status=value).status == "all"


def test_normalize_accepts_valid_values_case_insensitively() -> None:
    filters = normalize_filters(q="  teresa ", status="Disabled", user_type="STAFF", missing="Mail")
    assert (filters.q, filters.status, filters.user_type, filters.missing) == (
        "teresa",
        "disabled",
        "staff",
        "mail",
    )


def test_negative_stale_days_is_dropped() -> None:
    assert normalize_filters(stale_days=-5).stale_days is None
    assert normalize_filters(stale_days=0).stale_days == 0


# ---------- pasted campus IDs ----------


def test_a_pasted_list_shows_exactly_those_accounts() -> None:
    rows = build_rows(
        [
            _user(sam="a", ext3="V00192594"),
            _user(sam="b", ext3="V00192595"),
            _user(sam="c", ext3="200293426"),
        ],
        RULES,
    )
    matched = filter_rows(rows, normalize_filters(ids=["V00192594", "200293426"]))
    assert sorted(r["sam_account_name"] for r in matched) == ["a", "c"]


def test_a_pasted_v_form_id_matches_the_bare_digits_in_ad() -> None:
    # Both spellings are in use, and an email pastes whichever the sender had.
    rows = build_rows([_user(sam="a", ext3="00192594")], RULES)
    assert len(filter_rows(rows, normalize_filters(ids=["V00192594"]))) == 1


def test_pasted_ids_are_deduplicated_in_order() -> None:
    filters = normalize_filters(ids=["v00192594", " V00192595 ", "V00192594"])
    assert filters.ids == ("V00192594", "V00192595")


def test_an_account_with_no_campus_id_never_matches_a_paste() -> None:
    rows = build_rows([_user(sam="a", ext3="")], RULES)
    assert filter_rows(rows, normalize_filters(ids=["V00192594"])) == []


def test_the_ids_that_found_nobody_are_reported() -> None:
    rows = build_rows([_user(sam="a", ext3="V00192594")], RULES)
    filters = normalize_filters(ids=["V00192594", "V00999999"])
    matched = filter_rows(rows, filters)

    assert unmatched_pasted_ids(matched, filters.ids) == ["V00999999"]


def test_nothing_pasted_reports_nothing_missing() -> None:
    rows = build_rows([_user(sam="a")], RULES)
    assert unmatched_pasted_ids(rows, ()) == []
