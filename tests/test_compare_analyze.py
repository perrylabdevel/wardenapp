from __future__ import annotations

from app.ad.compare_analyze import compare_source_to_ad
from app.ad.user_record import ADUserRecord
from app.transform.source_parser import SourceRow


def _user(**kwargs: str) -> ADUserRecord:
    defaults = {
        "dn": "CN=Test,DC=mvsu,DC=edu",
        "ou": "mvsu",
        "sam_account_name": "test.user",
        "user_principal_name": "test.user@mvsu.edu",
        "mail": "test.user@mvsu.edu",
        "extension_attribute3": "202443911",
        "extension_attribute9": "",
        "given_name": "Test",
        "surname": "User",
        "display_name": "Test User",
        "enabled": True,
        "last_logon": None,
        "when_created": None,
    }
    defaults.update(kwargs)
    return ADUserRecord(**defaults)


def _csv_row(**kwargs: str) -> SourceRow:
    defaults = {
        "source_file": "fall.csv",
        "line_number": 2,
        "term": "202710",
        "student_id": "202443911",
        "fname": "Madison",
        "lname": "Corley",
        "ucid": "abc",
        "school_email": "madison.corley@mvsu.edu",
    }
    defaults.update(kwargs)
    return SourceRow(**defaults)


def test_csv_match_by_id() -> None:
    findings, summary = compare_source_to_ad(
        [_csv_row()],
        [_user(extension_attribute3="202443911", mail="madison.corley@mvsu.edu")],
        domain="mvsu.edu",
    )
    assert summary["CSV_MATCH"] == 1


def test_csv_missing_ad() -> None:
    findings, summary = compare_source_to_ad([_csv_row()], [], domain="mvsu.edu")
    assert summary["CSV_MISSING_AD"] == 1


def test_csv_mail_other_id() -> None:
    findings, summary = compare_source_to_ad(
        [_csv_row(student_id="202443911")],
        [_user(extension_attribute3="202356909", mail="madison.corley@mvsu.edu")],
        domain="mvsu.edu",
    )
    assert summary["CSV_MAIL_OTHER_ID"] == 1


def test_ad_only_not_in_csv() -> None:
    findings, summary = compare_source_to_ad(
        [_csv_row(student_id="111")],
        [_user(extension_attribute3="222")],
        domain="mvsu.edu",
    )
    assert summary["CSV_MISSING_AD"] == 1
    assert summary["AD_ONLY"] == 1
