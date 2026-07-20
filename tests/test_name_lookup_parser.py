from __future__ import annotations

import pytest

from app.transform.name_lookup import parse_names_text


def _parse_one(text: str):
    queries = parse_names_text(text)
    assert len(queries) == 1
    return queries[0]


def test_first_last() -> None:
    query = _parse_one("John Smith")
    assert query.given_name == "John"
    assert query.surname == "Smith"
    assert query.display_name_guess == "John Smith"
    assert query.parse_confidence == "high"
    assert not query.parse_error


def test_first_middle_last_is_compound_first() -> None:
    query = _parse_one("Mary Jane Williams")
    assert query.given_name == "Mary Jane"
    assert query.surname == "Williams"
    assert "COMPOUND_FIRST_NAME" in query.parse_flags


def test_last_comma_first() -> None:
    query = _parse_one("Williams, Mary Jane")
    assert query.given_name == "Mary Jane"
    assert query.surname == "Williams"
    assert "LAST_COMMA_FIRST" in query.parse_flags
    assert query.parse_confidence == "high"


def test_last_comma_first_with_initial() -> None:
    query = _parse_one("Smith, John A.")
    assert query.given_name == "John A."
    assert query.surname == "Smith"


def test_email_only_line() -> None:
    query = _parse_one("john.smith@mvsu.edu")
    assert query.email == "john.smith@mvsu.edu"
    assert "EMAIL_ONLY" in query.parse_flags
    assert not query.parse_error


def test_name_with_angle_email() -> None:
    query = _parse_one("John Smith <John.Smith@mvsu.edu>")
    assert query.email == "john.smith@mvsu.edu"
    assert query.given_name == "John"
    assert query.surname == "Smith"
    assert "EMAIL_PROVIDED" in query.parse_flags


def test_semicolon_splits_multiple_people() -> None:
    queries = parse_names_text("Smith, Robert; Lisa Ann Brown")
    assert len(queries) == 2
    assert queries[0].given_name == "Robert"
    assert queries[0].surname == "Smith"
    assert queries[1].given_name == "Lisa Ann"
    assert queries[1].surname == "Brown"
    assert all("MULTI_ON_LINE" in q.parse_flags for q in queries)


def test_and_splits_multiple_people() -> None:
    queries = parse_names_text("John Smith and Jane Doe")
    assert [(q.given_name, q.surname) for q in queries] == [("John", "Smith"), ("Jane", "Doe")]


def test_tab_and_pipe_split() -> None:
    queries = parse_names_text("John Smith\tJane Doe | Bob Brown")
    assert len(queries) == 3


def test_comma_paired_last_first_groups() -> None:
    queries = parse_names_text("Smith, John, Williams, Mary Jane")
    assert len(queries) == 2
    assert (queries[0].given_name, queries[0].surname) == ("John", "Smith")
    assert (queries[1].given_name, queries[1].surname) == ("Mary Jane", "Williams")
    assert all(q.parse_confidence == "medium" for q in queries)
    assert all("MULTI_ON_LINE" in q.parse_flags for q in queries)


def test_comma_between_full_names_splits_with_flag() -> None:
    queries = parse_names_text("John Smith, Mary Jane Williams")
    assert len(queries) == 2
    assert (queries[0].given_name, queries[0].surname) == ("John", "Smith")
    assert (queries[1].given_name, queries[1].surname) == ("Mary Jane", "Williams")
    assert all("AMBIGUOUS_PARSE" in q.parse_flags for q in queries)
    assert all(q.parse_confidence == "low" for q in queries)


def test_bare_multi_token_line_is_one_person() -> None:
    queries = parse_names_text("Mary Jane Smith Jones")
    assert len(queries) == 1
    assert queries[0].given_name == "Mary Jane Smith"
    assert queries[0].surname == "Jones"


def test_odd_comma_parts_do_not_split() -> None:
    queries = parse_names_text("Smith, John, Williams")
    assert len(queries) == 1
    assert "PARSE_LOW_CONFIDENCE" in queries[0].parse_flags
    assert queries[0].parse_confidence == "low"


def test_single_token_is_parse_error() -> None:
    query = _parse_one("Madonna")
    assert query.parse_error
    assert "Single token" in query.parse_error


def test_punctuation_only_is_parse_error() -> None:
    query = _parse_one("12345 --- !!")
    assert query.parse_error


def test_empty_and_boilerplate_lines_skipped() -> None:
    text = "\n".join(
        [
            "",
            "From: helpdesk@mvsu.edu",
            "Subject: account check",
            "> quoted reply",
            "John Smith",
            "",
        ]
    )
    queries = parse_names_text(text)
    assert len(queries) == 1
    assert queries[0].given_name == "John"
    assert queries[0].line_number == 5


def test_bullets_and_numbering_stripped() -> None:
    queries = parse_names_text("1. John Smith\n- Jane Doe\n• Bob Brown")
    assert [(q.given_name, q.surname) for q in queries] == [
        ("John", "Smith"),
        ("Jane", "Doe"),
        ("Bob", "Brown"),
    ]


def test_accents_normalized() -> None:
    query = _parse_one("José García")
    assert query.given_name == "Jose"
    assert query.surname == "Garcia"


def test_max_lines_raises() -> None:
    text = "\n".join(f"Person Number{i}" for i in range(6))
    with pytest.raises(ValueError, match="Too many lines"):
        parse_names_text(text, max_lines=5)


def test_max_names_per_line_becomes_parse_error() -> None:
    line = "; ".join(f"Person Number{i}" for i in range(5))
    queries = parse_names_text(line, max_names_per_line=3)
    assert len(queries) == 1
    assert queries[0].parse_error
    assert "max 3" in queries[0].parse_error

def test_name_id_suffix_format() -> None:
    queries = parse_names_text("Kaiden Parks-V00195688\nMariah Reed-Jones-V00196042")
    assert len(queries) == 2
    assert queries[0].student_id == "V00195688"
    assert queries[0].given_name == "Kaiden"
    assert queries[0].surname == "Parks"
    assert "CAMPUS_ID_SUFFIX" in queries[0].parse_flags
    assert queries[1].student_id == "V00196042"
    assert queries[1].surname == "Reed-Jones"
    assert not queries[0].parse_error


def test_campus_id_only() -> None:
    query = _parse_one("V00195688")
    assert query.student_id == "V00195688"
    assert "CAMPUS_ID_ONLY" in query.parse_flags
    assert not query.parse_error
