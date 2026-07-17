from __future__ import annotations

from app.ad.user_record import ADUserRecord, filter_excluded_ous, is_under_ou


def _user(dn: str) -> ADUserRecord:
    return ADUserRecord(
        dn=dn,
        ou="",
        sam_account_name="test",
        user_principal_name="test@mvsu.edu",
        mail="test@mvsu.edu",
        extension_attribute3="123",
        extension_attribute9="",
        given_name="Test",
        surname="User",
        display_name="Test User",
        enabled=True,
        last_logon=None,
        when_created=None,
    )


def test_is_under_ou() -> None:
    disabled = "OU=DISABLED,DC=mvsu,DC=edu"
    assert is_under_ou("CN=User,OU=DISABLED,DC=mvsu,DC=edu", disabled)
    assert not is_under_ou("CN=User,OU=process,OU=MVSU Students,DC=mvsu,DC=edu", disabled)


def test_filter_excluded_ous() -> None:
    disabled = "OU=DISABLED,DC=mvsu,DC=edu"
    users = [
        _user("CN=A,OU=DISABLED,DC=mvsu,DC=edu"),
        _user("CN=B,OU=process,OU=MVSU Students,DC=mvsu,DC=edu"),
    ]
    filtered = filter_excluded_ous(users, [disabled])
    assert len(filtered) == 1
    assert filtered[0].sam_account_name == "test"


def test_format_pwd_last_set() -> None:
    from datetime import datetime, timezone

    from app.ad.user_record import format_pwd_last_set

    assert format_pwd_last_set(0) == "Must change at next logon"
    assert format_pwd_last_set(datetime(1601, 1, 1, tzinfo=timezone.utc)) == "Must change at next logon"
    assert format_pwd_last_set(None) == ""
    ticks = 133_000_000_000_000_000
    formatted = format_pwd_last_set(ticks)
    assert formatted.startswith("2022-")
    assert "T" in formatted
