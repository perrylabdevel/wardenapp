from app.transform.names import (
    build_email,
    build_password,
    build_sam_account_base,
    compound_name_flags,
    truncate_for_suffix,
)


def test_build_sam_account_base() -> None:
    assert build_sam_account_base("Adriana", "Gates") == "adriana.gates"


def test_build_sam_account_base_compound_names() -> None:
    assert build_sam_account_base("Mary Jane", "Smith") == "mary.smith"
    assert build_sam_account_base("Jose", "Garcia Lopez") == "jose.lopez"
    assert build_sam_account_base("Mary Jane", "Smith Jones") == "mary.jones"


def test_build_password_compound_names() -> None:
    assert build_password("202542109", "Mary Jane", "Smith Jones") == "202542109@MJ"


def test_compound_name_flags() -> None:
    assert compound_name_flags("Mary Jane", "Smith") == ["COMPOUND_FIRST_NAME"]
    assert compound_name_flags("Jose", "Garcia Lopez") == ["COMPOUND_LAST_NAME"]
    assert compound_name_flags("Mary Jane", "Smith Jones") == [
        "COMPOUND_FIRST_NAME",
        "COMPOUND_LAST_NAME",
    ]


def test_build_password() -> None:
    assert build_password("202542109", "Adriana", "Gates") == "202542109@AG"


def test_build_email() -> None:
    assert build_email("Adriana", "Gates", "mvsu.edu") == "adriana.gates@mvsu.edu"


def test_build_pilot_student_base() -> None:
    from app.transform.names import build_pilot_student_base, build_pilot_student_local

    assert build_pilot_student_base("John", "Smith") == "jsmith"
    assert build_pilot_student_local("John", "Smith", 1) == "jsmith1"


def test_truncate_for_suffix() -> None:
    base = "christopher.williamson"
    truncated = truncate_for_suffix(base, 20, 3)
    assert len(truncated) <= 17
