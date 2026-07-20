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
