from app.transform.names import (
    build_pilot_student_base,
    build_pilot_student_email,
    build_pilot_student_local,
)
from app.transform.paste_list import parse_paste_list, parse_paste_list_line


def test_build_pilot_student_base() -> None:
    assert build_pilot_student_base("John", "Smith") == "jsmith"
    assert build_pilot_student_local("John", "Smith", 1) == "jsmith1"


def test_build_pilot_student_local() -> None:
    assert build_pilot_student_local("John", "Smith", 1) == "jsmith1"
    assert build_pilot_student_email("John", "Smith", 1, "students.mvsu.edu") == "jsmith1@students.mvsu.edu"


def test_parse_paste_list_line() -> None:
    parsed = parse_paste_list_line(1, "Tyler Crowell-V00191090")
    assert parsed.ok
    assert parsed.given_name == "Tyler"
    assert parsed.surname == "Crowell"
    assert parsed.student_id == "V00191090"

    compound = parse_paste_list_line(2, "Te'Lana Lee-Ross-V00196073")
    assert compound.ok
    assert compound.given_name == "Te'Lana"
    assert compound.surname == "Lee-Ross"
    assert "COMPOUND_SURNAME" in compound.parse_flags


def test_parse_paste_list_sample() -> None:
    text = """Tyler Crowell-V00191090
Sidney Marshall-202354414
bad line
"""
    rows, issues = parse_paste_list(text)
    assert len(rows) == 2
    assert len(issues) == 1
    assert rows[0].student_id == "V00191090"
    assert rows[1].student_id == "202354414"
