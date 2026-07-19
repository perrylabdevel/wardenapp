from __future__ import annotations

from app.ad.user_record import ADUserRecord
from app.transform.name_lookup import (
    NameLookupQuery,
    build_ldap_candidate_filter,
    match_queries,
    parse_names_text,
)


def _user(**kwargs) -> ADUserRecord:
    defaults = {
        "dn": "CN=John Smith,OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        "ou": "MVSU Students / process",
        "sam_account_name": "john.smith",
        "user_principal_name": "john.smith@mvsu.edu",
        "mail": "john.smith@mvsu.edu",
        "extension_attribute3": "201247742",
        "extension_attribute9": "",
        "given_name": "John",
        "surname": "Smith",
        "display_name": "John Smith",
        "enabled": True,
        "last_logon": None,
        "when_created": None,
    }
    defaults.update(kwargs)
    return ADUserRecord(**defaults)


def _lookup(text: str, users: list[ADUserRecord]):
    return match_queries(parse_names_text(text), users)


def test_exact_given_sn_found() -> None:
    rows, summary = _lookup("John Smith", [_user()])
    assert summary == {"FOUND": 1}
    assert rows[0]["match_tier"] == "exact_given_sn"
    assert rows[0]["extension_attribute3"] == "201247742"
    assert rows[0]["distinguished_name"].startswith("CN=John Smith")


def test_match_is_case_and_accent_insensitive() -> None:
    rows, _ = _lookup("josé garcía", [_user(given_name="Jose", surname="Garcia", display_name="Jose Garcia")])
    assert rows[0]["status"] == "FOUND"


def test_compound_given_exact_match() -> None:
    users = [
        _user(
            given_name="Mary Jane",
            surname="Williams",
            display_name="Mary Jane Williams",
            sam_account_name="mary.williams",
        )
    ]
    rows, _ = _lookup("Mary Jane Williams", users)
    assert rows[0]["status"] == "FOUND"
    assert rows[0]["match_tier"] == "exact_given_sn"


def test_not_found() -> None:
    rows, summary = _lookup("Carlos Mendez", [_user()])
    assert summary == {"NOT_FOUND": 1}
    assert rows[0]["ad_display_name"] == ""
    assert rows[0]["distinguished_name"] == ""


def test_duplicate_exact_names_are_ambiguous() -> None:
    users = [
        _user(),
        _user(
            dn="CN=John Smith 2,OU=MVSU Employees,DC=mvsu,DC=edu",
            sam_account_name="john.smith2",
            mail="john.smith2@mvsu.edu",
            user_principal_name="john.smith2@mvsu.edu",
            extension_attribute3="999999999",
        ),
    ]
    rows, summary = _lookup("John Smith", users)
    assert summary == {"AMBIGUOUS": 1}
    assert rows[0]["candidate_count"] == 2
    assert len(rows[0]["candidates"]) == 2
    # Never auto-pick a candidate.
    assert rows[0]["distinguished_name"] == ""


def test_email_tier_wins_over_name() -> None:
    users = [_user(), _user(dn="CN=Other,DC=mvsu,DC=edu", given_name="Other", surname="Person",
                            display_name="Other Person", mail="other@mvsu.edu",
                            user_principal_name="other@mvsu.edu", sam_account_name="other.person")]
    rows, _ = _lookup("john.smith@mvsu.edu", users)
    assert rows[0]["status"] == "FOUND"
    assert rows[0]["match_tier"] == "email"


def test_email_not_found_without_name_is_not_found() -> None:
    rows, _ = _lookup("ghost@mvsu.edu", [_user()])
    assert rows[0]["status"] == "NOT_FOUND"
    assert rows[0]["match_tier"] == "email"


def test_email_not_found_falls_back_to_name() -> None:
    rows, _ = _lookup("John Smith <old.address@gmail.com>", [_user()])
    assert rows[0]["status"] == "FOUND"
    assert rows[0]["match_tier"] == "exact_given_sn"
    assert "fell back to name match" in rows[0]["details"]


def test_display_name_tier() -> None:
    # givenName/sn blank in AD, but displayName matches.
    users = [_user(given_name="", surname="", display_name="John Smith")]
    rows, _ = _lookup("John Smith", users)
    assert rows[0]["status"] == "FOUND"
    assert rows[0]["match_tier"] == "exact_display_name"


def test_derived_sam_tier_uses_primary_tokens() -> None:
    # AD stores different display/given spelling but the import-rule SAM matches.
    users = [
        _user(
            given_name="Jonathan",
            surname="Smith-Extra",
            display_name="Jonathan Smith-Extra",
            sam_account_name="mary.williams",
        )
    ]
    rows, _ = _lookup("Mary Jane Williams", users)
    assert rows[0]["status"] == "FOUND"
    assert rows[0]["match_tier"] == "derived_sam"


def test_candidate_scan_single_hit_on_compound_surname() -> None:
    # "Mary Jane Smith Jones" parses as given="Mary Jane Smith", sn="Jones";
    # AD stores given="Mary Jane", sn="Smith Jones" — token scan still finds it.
    users = [
        _user(
            given_name="Mary Jane",
            surname="Smith Jones",
            display_name="Mary J. Smith Jones",
            sam_account_name="mjones2",
        )
    ]
    rows, _ = _lookup("Mary Jane Smith Jones", users)
    assert rows[0]["status"] == "FOUND"
    assert rows[0]["match_tier"] == "candidate_scan"


def test_candidate_scan_multiple_hits_ambiguous() -> None:
    users = [
        _user(dn=f"CN=U{i},DC=mvsu,DC=edu", given_name="John A", surname="Smith",
              display_name=f"John A Smith {i}", sam_account_name=f"john{i}.smith",
              mail=f"john{i}@mvsu.edu", user_principal_name=f"john{i}@mvsu.edu")
        for i in range(3)
    ]
    rows, _ = _lookup("John Smith", users)
    assert rows[0]["status"] == "AMBIGUOUS"
    assert rows[0]["match_tier"] == "candidate_scan"
    assert rows[0]["candidate_count"] == 3


def test_candidate_list_capped_at_five() -> None:
    users = [
        _user(dn=f"CN=U{i},DC=mvsu,DC=edu", given_name="John B", surname="Smith",
              display_name=f"John B Smith {i}", sam_account_name=f"johnb{i}.smith",
              mail=f"johnb{i}@mvsu.edu", user_principal_name=f"johnb{i}@mvsu.edu")
        for i in range(7)
    ]
    rows, _ = _lookup("John Smith", users)
    assert rows[0]["status"] == "AMBIGUOUS"
    assert rows[0]["candidate_count"] == 7
    assert len(rows[0]["candidates"]) == 5


def test_parse_error_rows_flow_through() -> None:
    rows, summary = _lookup("Madonna", [_user()])
    assert summary == {"PARSE_ERROR": 1}
    assert rows[0]["details"]


def test_summary_counts_multiple_statuses() -> None:
    text = "John Smith\nCarlos Mendez\nMadonna"
    rows, summary = _lookup(text, [_user()])
    assert summary == {"FOUND": 1, "NOT_FOUND": 1, "PARSE_ERROR": 1}
    assert len(rows) == 3


def test_disabled_account_still_found_with_enabled_flag() -> None:
    rows, _ = _lookup("John Smith", [_user(enabled=False)])
    assert rows[0]["status"] == "FOUND"
    assert rows[0]["enabled"] is False


def test_ldap_candidate_filter_contents() -> None:
    query = parse_names_text("Mary Jane Williams")[0]
    ldap_filter = build_ldap_candidate_filter(query)
    assert ldap_filter.startswith("(&(objectCategory=person)(objectClass=user)(!(sAMAccountName=*$))")
    assert "(&(givenName=Mary Jane)(sn=Williams))" in ldap_filter
    assert "(displayName=Mary Jane Williams)" in ldap_filter
    assert "(sAMAccountName=mary.williams)" in ldap_filter
    assert "(&(givenName=Mary*)(sn=*Williams))" in ldap_filter


def test_ldap_candidate_filter_email() -> None:
    query = parse_names_text("john.smith@mvsu.edu")[0]
    ldap_filter = build_ldap_candidate_filter(query)
    assert "(mail=john.smith@mvsu.edu)" in ldap_filter
    assert "(userPrincipalName=john.smith@mvsu.edu)" in ldap_filter


def test_ldap_candidate_filter_escapes_special_chars() -> None:
    # The parser never emits LDAP metacharacters, but the builder must still escape.
    query = NameLookupQuery(
        line_number=1,
        raw_line="Jo*hn Smi(th)",
        segment="Jo*hn Smi(th)",
        given_name="Jo*hn",
        surname="Smi(th)",
        display_name_guess="Jo*hn Smi(th)",
    )
    ldap_filter = build_ldap_candidate_filter(query)
    assert "\\2a" in ldap_filter
    assert "\\28" in ldap_filter
    assert "\\29" in ldap_filter


def test_ldap_candidate_filter_empty_for_parse_error() -> None:
    query = parse_names_text("Madonna")[0]
    assert build_ldap_candidate_filter(query) == ""
