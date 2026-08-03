from __future__ import annotations

from app.services.import_service import dicts_to_planned_users
from app.transform.source_parser import SourceRow
from app.transform.planner import RowStatus, SuffixStrategy, plan_user


def _row(**kwargs: str) -> SourceRow:
    defaults = {
        "source_file": "test.csv",
        "line_number": 2,
        "term": "",
        "student_id": "V00194539",
        "fname": "Allyson",
        "lname": "Wilson",
        "ucid": "ucid-1",
        "school_email": "",
    }
    defaults.update(kwargs)
    return SourceRow(**defaults)


def test_plan_user_skips_when_base_mail_exists() -> None:
    user = plan_user(
        _row(),
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=Students,DC=mvsu,DC=edu",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        id_exists=False,
        sam_exists=lambda _sam: False,
        mail_exists=lambda mail: mail == "allyson.wilson@mvsu.edu",
    )

    assert user.status == RowStatus.DUPLICATE_MAIL
    assert user.flags == ["DUPLICATE_MAIL"]


def test_plan_user_uses_school_email_when_not_in_ad() -> None:
    user = plan_user(
        _row(
            student_id="201943710",
            fname="Carlos",
            lname="Mendez",
            school_email="carlos.mendez@mvsu.edu",
        ),
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=Students,DC=mvsu,DC=edu",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        id_exists=False,
        sam_exists=lambda _sam: False,
        mail_exists=lambda _mail: False,
    )

    assert user.status == RowStatus.READY
    assert user.mail == "carlos.mendez@mvsu.edu"
    assert user.sam_account_name == "carlos.mendez"
    assert "USES_SCHOOL_EMAIL" in user.flags


def test_plan_user_still_suffixes_sam_when_mail_is_available() -> None:
    user = plan_user(
        _row(),
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=Students,DC=mvsu,DC=edu",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        id_exists=False,
        sam_exists=lambda sam: sam == "allyson.wilson",
        mail_exists=lambda _mail: False,
    )

    assert user.status == RowStatus.SAM_SUFFIXED
    assert user.sam_account_name == "allyson.wilson1"
    assert user.mail == "allyson.wilson@mvsu.edu"


def test_plan_user_checks_id_before_mail() -> None:
    user = plan_user(
        _row(),
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=Students,DC=mvsu,DC=edu",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        id_exists=True,
        sam_exists=lambda _sam: False,
        mail_exists=lambda _mail: True,
    )

    assert user.status == RowStatus.DUPLICATE_ID


def test_plan_and_import_round_trip_preserves_communication_fields() -> None:
    user = plan_user(
        _row(
            raw={
                "PHONE_AREA_CODE1": "066",
                "PHONE_NUMBER1": "0123456",
                "FINAID": "adelynkirkland13@example.com",
                "WORK1": "angela.martin@mvsu.edu",
            }
        ),
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=Students,DC=mvsu,DC=edu",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        id_exists=False,
        sam_exists=lambda _sam: False,
        mail_exists=lambda _mail: False,
    )

    payload = user.to_dict()
    assert "password" not in payload
    assert payload["phone_area_code1"] == "066"
    assert payload["phone_number1"] == "0123456"
    assert payload["finaid"] == "adelynkirkland13@example.com"
    assert payload["work1"] == "angela.martin@mvsu.edu"

    restored = dicts_to_planned_users([payload])[0]
    assert restored.phone_area_code1 == "066"
    assert restored.phone_number1 == "0123456"
    assert restored.finaid == "adelynkirkland13@example.com"
    assert restored.work1 == "angela.martin@mvsu.edu"
