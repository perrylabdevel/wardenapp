from __future__ import annotations

import io

from app.transform.source_parser import (
    CsvFormat,
    communication_fields,
    detect_csv_format,
    parse_source_csv,
)
from app.transform.names import institutional_email


STAFF_CSV = """\
"ID","LAST_NAME","FIRST_NAME","JOB_TITLE","DEPARTMENT","EMAIL_ADDRESS","EXT","LDP","SALT","UCID"
201646050,Azeem,"Zahir ","Associate Professor Graduate","Mass Communication",zahir.azeem@mvsu.edu,zazeem,,VQFPKHU5,0A1B2C3D9DFE14A3E0534B96010AF140
201542660,Applewood,"Janelle ","Reading Instructor","Developmental Studies Program",janelle.applewood@example.com,japplewo,,00TESTID,0A1B2C3DAD5B14A3E0534B96010AF140
202243694,Armstrong,"Keith Trimble",Driver,"Mass Transit",,karmstr9,,2Z9GQMXE,E3DB2A1D50F756F9E0533281010A0F8B
"""

STUDENT_CSV = """\
"TERM","ID","L4","FNAME","MI","LNAME","SCHOOL","UCID"
202710,202542109,7654,Adriana,J,Gates,adriana.gates@mvsu.edu,30A04EE50B6B0F5FE0633281010A7A11
"""


def test_detect_staff_csv_format() -> None:
    assert detect_csv_format(["ID", "FIRST_NAME", "LAST_NAME", "UCID"]) == CsvFormat.STAFF


def test_detect_student_csv_format() -> None:
    assert detect_csv_format(["TERM", "ID", "FNAME", "LNAME", "UCID"]) == CsvFormat.STUDENT


def test_parse_staff_csv_maps_columns_and_institutional_email() -> None:
    rows, issues = parse_source_csv(io.StringIO(STAFF_CSV), "emails.csv")
    assert issues == []
    assert len(rows) == 3

    zahir = rows[0]
    assert zahir.csv_format == "staff"
    assert zahir.student_id == "201646050"
    assert zahir.fname == "Zahir"
    assert zahir.lname == "Azeem"
    assert zahir.school_email == "zahir.azeem@mvsu.edu"

    janelle = rows[1]
    assert janelle.school_email == ""
    assert janelle.raw["EMAIL_ADDRESS"] == "janelle.applewood@example.com"

    keith = rows[2]
    assert keith.school_email == ""
    assert keith.fname == "Keith Trimble"


def test_parse_student_csv_still_works() -> None:
    rows, issues = parse_source_csv(io.StringIO(STUDENT_CSV), "students.csv")
    assert issues == []
    assert len(rows) == 1
    assert rows[0].csv_format == "student"
    assert rows[0].school_email == "adriana.gates@mvsu.edu"


def test_parse_student_csv_preserves_communication_fields_as_strings() -> None:
    csv_text = (
        '"TERM","ID","FNAME","LNAME","UCID","PHONE_AREA_CODE1","PHONE_NUMBER1","FINAID","WORK1"\n'
        '202710,202542109,Adriana,Gates,ucid,066,0123456,adelynkirkland13@example.com,angela.martin@mvsu.edu\n'
    )
    rows, issues = parse_source_csv(io.StringIO(csv_text), "students.csv")

    assert issues == []
    assert communication_fields(rows[0]) == {
        "phone_area_code1": "066",
        "phone_number1": "0123456",
        "finaid": "adelynkirkland13@example.com",
        "work1": "angela.martin@mvsu.edu",
    }


def test_parse_student_csv_missing_communication_fields_defaults_empty() -> None:
    rows, issues = parse_source_csv(io.StringIO(STUDENT_CSV), "students.csv")

    assert issues == []
    assert communication_fields(rows[0]) == {
        "phone_area_code1": "",
        "phone_number1": "",
        "finaid": "",
        "work1": "",
    }


def test_parse_staff_csv_cp1252_encoding() -> None:
    csv_bytes = STAFF_CSV.encode("cp1252")
    rows, issues = parse_source_csv(io.BytesIO(csv_bytes), "staff_cp1252.csv")
    assert issues == []
    assert len(rows) == 3


def test_parse_staff_csv_cp1252_nonbreaking_space() -> None:
    csv_text = (
        '"ID","LAST_NAME","FIRST_NAME","EMAIL_ADDRESS","UCID"\n'
        '201646050,Azeem,"Zahir\xa0","zahir.azeem@mvsu.edu",abc\n'
    )
    rows, issues = parse_source_csv(io.BytesIO(csv_text.encode("cp1252")), "nbsp.csv")
    assert issues == []
    assert rows[0].fname == "Zahir\xa0".strip() or rows[0].fname == "Zahir"
    assert institutional_email("name@mvsu.edu", "mvsu.edu") == "name@mvsu.edu"
    assert institutional_email("name@gmail.com", "mvsu.edu") == ""
    assert institutional_email("name", "mvsu.edu") == "name@mvsu.edu"
