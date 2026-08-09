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


def test_a_space_separates_the_name_from_the_id() -> None:
    """The format the roster exports actually produce.

    This parser was written for "Tyler Crowell-V00191090" and rejected
    "Tyler Crowell V00191090", which is what people paste. Requiring the
    hyphen meant a find-and-replace before every import - friction with nothing
    on the other side of it.
    """
    parsed = parse_paste_list_line(1, "Abdul-Rashid Zaman V00196905")
    assert parsed.ok
    assert parsed.given_name == "Abdul-Rashid"
    assert parsed.surname == "Zaman"
    assert parsed.student_id == "V00196905"


def test_a_space_separated_numeric_id_is_accepted() -> None:
    parsed = parse_paste_list_line(1, "Brittany Gray 200279205")
    assert parsed.ok
    assert parsed.student_id == "200279205"


def test_a_hyphenated_surname_still_beats_the_space_form() -> None:
    """The regex stays greedy for exactly this.

    Non-greedy matching would split "Te'Lana Lee-Ross-V00196073" at the first
    separator and call the surname "Lee-Ross-V00196073" - or worse, succeed with
    the wrong name. Greedy anchors to the last separator that leaves a valid ID.
    """
    parsed = parse_paste_list_line(1, "Te'Lana Lee-Ross-V00196073")
    assert parsed.ok
    assert parsed.given_name == "Te'Lana"
    assert parsed.surname == "Lee-Ross"
    assert parsed.student_id == "V00196073"
    assert "COMPOUND_SURNAME" in parsed.parse_flags


def test_a_multi_token_given_name_keeps_only_the_last_token_as_surname() -> None:
    """Documented, not asserted as correct.

    "Alessandro Alvarez da Fonseca" yields surname "Fonseca" and given name
    "Alessandro Alvarez da". For a Portuguese or Spanish name that is very
    likely wrong, and the parser has no way to know. It is why the preview
    exists - the operator reads the split before anything is created.
    """
    parsed = parse_paste_list_line(1, "Alessandro Alvarez da Fonseca V00195540")
    assert parsed.ok
    assert parsed.given_name == "Alessandro Alvarez da"
    assert parsed.surname == "Fonseca"


def test_extra_whitespace_around_the_separator_is_tolerated() -> None:
    for line in ("Tyler Crowell  V00191090", "Tyler Crowell - V00191090"):
        parsed = parse_paste_list_line(1, line)
        assert parsed.ok, line
        assert parsed.student_id == "V00191090"


def test_a_line_with_no_id_is_still_rejected_with_a_usable_message() -> None:
    parsed = parse_paste_list_line(1, "Just A Name")
    assert not parsed.ok
    assert "campus ID" in parsed.error
    assert "V00191090" in parsed.error  # shows the shape rather than describing it


def test_the_real_roster_paste_parses_end_to_end() -> None:
    """The exact nine lines that failed on the pilot host."""
    text = "\n".join(
        [
            "Abdul-Rashid Zaman V00196905",
            "Alessandro Alvarez da Fonseca V00195540",
            "Brittany Gray 200279205",
            "Andrew Barrow V00196904",
            "Earl Jones V00196903",
            "Ahmad Karim V00196921",
            "Abubaker Zaheer V00196906",
            "Elvan Aydin V00196902",
            "Wing Hong Victor Yuen V00196910",
        ]
    )
    rows, issues = parse_paste_list(text)
    assert issues == [], issues
    assert len(rows) == 9
