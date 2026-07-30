from __future__ import annotations

import uuid

from app.transform.proxy import diff_proxy_addresses, expected_proxy_addresses


def test_expected_proxy_addresses_mvsu() -> None:
    addresses = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert addresses == [
        "SMTP:teresa.jones@mvsu.edu",
        "smtp:teresa.jones@mvsu.onmicrosoft.com",
    ]


def test_expected_proxy_includes_upn_when_different() -> None:
    addresses = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@students.mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert "smtp:teresa.jones@students.mvsu.edu" in addresses


def test_diff_proxy_flags_stale_misspelling() -> None:
    current = [
        "SMTP:teresa.jones@mvsu.edu",
        "smtp:tamara.jones@mvsu.edu",
        "smtp:tamara.jones@mvsu.onmicrosoft.com",
    ]
    expected = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    diff = diff_proxy_addresses(
        current,
        expected,
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        sam="teresa.jones",
    )
    assert diff.healthy is False
    statuses = {entry.address: entry.status for entry in diff.entries}
    assert statuses["smtp:tamara.jones@mvsu.edu"] == "stale"
    assert statuses["smtp:tamara.jones@mvsu.onmicrosoft.com"] == "stale"
    assert any(entry.status == "missing" for entry in diff.entries)


def test_diff_proxy_healthy_when_aligned() -> None:
    expected = expected_proxy_addresses(
        "john.smith@mvsu.edu",
        "john.smith@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    diff = diff_proxy_addresses(
        expected,
        expected,
        mail="john.smith@mvsu.edu",
        upn="john.smith@mvsu.edu",
        sam="john.smith",
    )
    assert diff.healthy is True


def test_diff_proxy_does_not_treat_smtp_secondary_as_primary() -> None:
    """Lowercase smtp: aliases must not count as duplicate SMTP primaries."""
    current = [
        "SMTP:john.smith@mvsu.edu",
        "smtp:john.smith@mvsu.onmicrosoft.com",
    ]
    expected = expected_proxy_addresses(
        "john.smith@mvsu.edu",
        "john.smith@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    diff = diff_proxy_addresses(
        current,
        expected,
        mail="john.smith@mvsu.edu",
        upn="john.smith@mvsu.edu",
        sam="john.smith",
    )
    assert diff.healthy is True
    assert all(entry.status == "ok" for entry in diff.entries)


def test_diff_proxy_keeps_x500_as_informational() -> None:
    current = [
        "x500:/o=ExchangeLabs/ou=test",
        "SMTP:adriana.gates@mvsu.edu",
        "smtp:adriana.gates@mvsu.onmicrosoft.com",
    ]
    expected = expected_proxy_addresses(
        "adriana.gates@mvsu.edu",
        "adriana.gates@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    diff = diff_proxy_addresses(
        current,
        expected,
        mail="adriana.gates@mvsu.edu",
        upn="adriana.gates@mvsu.edu",
        sam="adriana.gates",
    )
    assert diff.healthy is True
    statuses = {entry.address: entry.status for entry in diff.entries}
    assert statuses[current[0]] == "kept"


def test_merge_proxy_addresses_preserves_x500() -> None:
    from app.transform.proxy import merge_proxy_addresses

    current = ["x500:/o=ExchangeLabs/ou=test"]
    expected = expected_proxy_addresses(
        "adriana.gates@mvsu.edu",
        "adriana.gates@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    merged = merge_proxy_addresses(current, expected)
    assert expected[0] in merged
    assert current[0] in merged


def test_on_prem_expected_set_excludes_onmicrosoft() -> None:
    """On-prem expected set is built with onmicrosoft_domain='' (MOERA is cloud-owned)."""
    addresses = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@mvsu.edu",
        onmicrosoft_domain="",
    )
    assert addresses == ["SMTP:teresa.jones@mvsu.edu"]


def test_diff_marks_matching_onmicrosoft_as_kept_on_prem() -> None:
    """A correct onmicrosoft alias on-prem is informational, not drift."""
    current = [
        "SMTP:teresa.jones@mvsu.edu",
        "smtp:teresa.jones@mvsu.onmicrosoft.com",
    ]
    expected = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@mvsu.edu",
        onmicrosoft_domain="",
    )
    diff = diff_proxy_addresses(
        current,
        expected,
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        sam="teresa.jones",
    )
    assert diff.healthy is True
    statuses = {entry.address: entry.status for entry in diff.entries}
    assert statuses["smtp:teresa.jones@mvsu.onmicrosoft.com"] == "kept"


def test_diff_still_flags_stale_onmicrosoft_on_prem() -> None:
    """A misspelled onmicrosoft alias (rename aftermath) is still drift."""
    current = [
        "SMTP:teresa.jones@mvsu.edu",
        "smtp:tamara.jones@mvsu.onmicrosoft.com",
    ]
    expected = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@mvsu.edu",
        onmicrosoft_domain="",
    )
    diff = diff_proxy_addresses(
        current,
        expected,
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        sam="teresa.jones",
    )
    assert diff.healthy is False
    statuses = {entry.address: entry.status for entry in diff.entries}
    assert statuses["smtp:tamara.jones@mvsu.onmicrosoft.com"] == "stale"


def test_merge_keeps_matching_onmicrosoft_drops_stale() -> None:
    from app.transform.proxy import merge_proxy_addresses

    current = [
        "x500:/o=ExchangeLabs/ou=test",
        "smtp:teresa.jones@mvsu.onmicrosoft.com",
        "smtp:tamara.jones@mvsu.onmicrosoft.com",
    ]
    expected = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@mvsu.edu",
        onmicrosoft_domain="",
    )
    merged = merge_proxy_addresses(
        current,
        expected,
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        sam="teresa.jones",
    )
    assert "SMTP:teresa.jones@mvsu.edu" in merged
    assert "x500:/o=ExchangeLabs/ou=test" in merged
    assert "smtp:teresa.jones@mvsu.onmicrosoft.com" in merged
    assert "smtp:tamara.jones@mvsu.onmicrosoft.com" not in merged


def test_diff_keeps_pilot_legacy_mvsu_alias() -> None:
    """Tyler Crowell scenario: migrated to @students.mvsu.edu with old @mvsu.edu smtp alias."""
    current = [
        "SMTP:tcrowell1@students.mvsu.edu",
        "smtp:tyler.crowell@mvsu.edu",
        "x500:/o=ExchangeLabs/ou=test",
    ]
    expected = expected_proxy_addresses(
        "tcrowell1@students.mvsu.edu",
        "tcrowell1@students.mvsu.edu",
        onmicrosoft_domain="",
    )
    diff = diff_proxy_addresses(
        current,
        expected,
        mail="tcrowell1@students.mvsu.edu",
        upn="tcrowell1@students.mvsu.edu",
        sam="tcrowell1",
    )
    assert diff.healthy is True
    statuses = {entry.address: entry.status for entry in diff.entries}
    assert statuses["smtp:tyler.crowell@mvsu.edu"] == "kept"
    assert statuses["SMTP:tcrowell1@students.mvsu.edu"] == "ok"


def test_merge_keeps_pilot_legacy_mvsu_alias() -> None:
    from app.transform.proxy import merge_proxy_addresses

    current = [
        "SMTP:tcrowell1@students.mvsu.edu",
        "smtp:tyler.crowell@mvsu.edu",
        "x500:/o=ExchangeLabs/ou=test",
    ]
    expected = expected_proxy_addresses(
        "tcrowell1@students.mvsu.edu",
        "tcrowell1@students.mvsu.edu",
        onmicrosoft_domain="",
    )
    merged = merge_proxy_addresses(
        current,
        expected,
        mail="tcrowell1@students.mvsu.edu",
        upn="tcrowell1@students.mvsu.edu",
        sam="tcrowell1",
    )
    assert "smtp:tyler.crowell@mvsu.edu" in merged


def test_diff_still_flags_stale_mvsu_alias_for_non_pilot_user() -> None:
    current = [
        "SMTP:teresa.jones@mvsu.edu",
        "smtp:tamara.jones@mvsu.edu",
    ]
    expected = expected_proxy_addresses(
        "teresa.jones@mvsu.edu",
        "teresa.jones@mvsu.edu",
        onmicrosoft_domain="",
    )
    diff = diff_proxy_addresses(
        current,
        expected,
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        sam="teresa.jones",
    )
    assert diff.healthy is False
    statuses = {entry.address: entry.status for entry in diff.entries}
    assert statuses["smtp:tamara.jones@mvsu.edu"] == "stale"


def test_expected_proxy_ignores_case_only_upn_difference() -> None:
    addresses = expected_proxy_addresses(
        "John.Smith@mvsu.edu",
        "john.smith@mvsu.edu",
        onmicrosoft_domain="",
    )
    assert addresses == ["SMTP:John.Smith@mvsu.edu"]


# --- system-owned prefixes -------------------------------------------------


def test_spo_address_is_kept_not_flagged_stale() -> None:
    """The bug this came from: a SharePoint address shown as drift on a healthy account."""
    from app.transform.proxy import diff_proxy_addresses, expected_proxy_addresses

    mail = "joshua.chavez@mvsu.edu"
    spo = "SPO:SPO_9c6e2216-9022-464f-87a5-8064d1329a5c@SPO_00000000-0000-0000-0000-000000000001"
    expected = expected_proxy_addresses(mail, mail, onmicrosoft_domain="mvsu.onmicrosoft.com")
    diff = diff_proxy_addresses(
        [f"SMTP:{mail}", "SIP:joshua.chavez@mvsu.edu", "smtp:joshua.chavez@mvsu.onmicrosoft.com", spo],
        expected,
        mail=mail,
        upn=mail,
        sam="joshua.chavez",
    )

    statuses = {entry.address: entry.status for entry in diff.entries}
    assert statuses[spo] == "kept"
    assert diff.healthy is True


def test_an_unfamiliar_system_prefix_is_named_in_the_detail() -> None:
    """Preserved, but not silently — an operator should see what it is."""
    from app.transform.proxy import diff_proxy_addresses, expected_proxy_addresses

    mail = "joshua.chavez@mvsu.edu"
    expected = expected_proxy_addresses(mail, mail, onmicrosoft_domain="mvsu.onmicrosoft.com")
    diff = diff_proxy_addresses(
        [f"SMTP:{mail}", "TEAMS:something@example.com"],
        expected,
        mail=mail,
        upn=mail,
        sam="joshua.chavez",
    )

    details = {entry.address: entry.detail for entry in diff.entries}
    assert details["TEAMS:something@example.com"] == "TEAMS address — system-owned, preserved on heal"
    assert details[f"SMTP:{mail}"] == "expected"


def test_heal_does_not_strip_a_system_address_it_has_never_seen() -> None:
    """merge_proxy_addresses used the same allowlist, so a heal would have dropped SPO."""
    from app.transform.proxy import expected_proxy_addresses, merge_proxy_addresses

    mail = "joshua.chavez@mvsu.edu"
    spo = "SPO:SPO_9c6e2216-9022-464f-87a5-8064d1329a5c@SPO_00000000-0000-0000-0000-000000000001"
    expected = expected_proxy_addresses(mail, mail, onmicrosoft_domain="mvsu.onmicrosoft.com")
    merged = merge_proxy_addresses(
        [f"SMTP:{mail}", spo, "smtp:old.name@mvsu.edu"],
        expected,
        mail=mail,
        upn=mail,
        sam="joshua.chavez",
    )

    assert spo in merged
    assert "smtp:old.name@mvsu.edu" not in merged  # stale smtp aliases still go


def test_a_stale_entry_always_makes_the_check_unhealthy() -> None:
    """A ✗ in the list and "Aligned" in the header cannot both be true."""
    from app.transform.proxy import diff_proxy_addresses, expected_proxy_addresses

    mail = "joshua.chavez@mvsu.edu"
    expected = expected_proxy_addresses(mail, mail, onmicrosoft_domain="mvsu.onmicrosoft.com")
    diff = diff_proxy_addresses(
        [f"SMTP:{mail}", "smtp:"],
        expected,
        mail=mail,
        upn=mail,
        sam="joshua.chavez",
    )

    stale = [entry for entry in diff.entries if entry.status == "stale"]
    assert stale, "expected the malformed entry to be flagged"
    assert diff.healthy is False


def test_a_bare_address_without_a_prefix_is_not_treated_as_system_owned() -> None:
    from app.transform.proxy import is_preserved_proxy_address

    assert is_preserved_proxy_address("joshua.chavez@mvsu.edu") is False
    assert is_preserved_proxy_address("smtp:joshua.chavez@mvsu.edu") is False
    assert is_preserved_proxy_address("SMTP:joshua.chavez@mvsu.edu") is False
    assert is_preserved_proxy_address("SPO:SPO_a@SPO_b") is True
    assert is_preserved_proxy_address("x500:/o=ExchangeLabs/ou=Exchange") is True
