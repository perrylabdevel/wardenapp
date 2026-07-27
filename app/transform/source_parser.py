from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from enum import Enum
from typing import BinaryIO, TextIO

from app.transform.names import institutional_email


class CsvFormat(str, Enum):
    STUDENT = "student"
    STAFF = "staff"


STUDENT_REQUIRED_COLUMNS = ("ID", "FNAME", "LNAME", "UCID")
STAFF_REQUIRED_COLUMNS = ("ID", "FIRST_NAME", "LAST_NAME", "UCID")
COMMUNICATION_FIELD_MAP = {
    "phone_area_code1": "PHONE_AREA_CODE1",
    "phone_number1": "PHONE_NUMBER1",
    "finaid": "FINAID",
    "work1": "WORK1",
}

# Backward-compatible alias used by older imports/tests.
REQUIRED_COLUMNS = STUDENT_REQUIRED_COLUMNS


@dataclass
class SourceRow:
    source_file: str
    line_number: int
    term: str
    student_id: str
    fname: str
    lname: str
    ucid: str
    school_email: str = ""
    csv_format: str = CsvFormat.STUDENT.value
    raw: dict[str, str] = field(default_factory=dict)


@dataclass
class ParseIssue:
    source_file: str
    line_number: int
    code: str
    message: str
    student_id: str = ""


def communication_fields(row: SourceRow) -> dict[str, str]:
    """Project the future-dispatch fields without exposing arbitrary source columns."""
    return {
        field: str(row.raw.get(source_column) or "").strip()
        for field, source_column in COMMUNICATION_FIELD_MAP.items()
    }


def _decode_csv_bytes(data: bytes) -> str:
    """Source exports are usually UTF-8 but Excel on Windows often saves cp1252."""
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _open_text(handle: BinaryIO | TextIO) -> TextIO:
    if isinstance(handle, io.TextIOBase):
        return handle  # type: ignore[return-value]
    raw = handle.read()
    if isinstance(raw, str):
        return io.StringIO(raw)
    return io.StringIO(_decode_csv_bytes(bytes(raw)))


def detect_csv_format(fieldnames: list[str] | None) -> CsvFormat | None:
    if not fieldnames:
        return None
    columns = {name.strip().upper() for name in fieldnames if name}
    if all(col in columns for col in STUDENT_REQUIRED_COLUMNS):
        return CsvFormat.STUDENT
    if all(col in columns for col in STAFF_REQUIRED_COLUMNS):
        return CsvFormat.STAFF
    return None


def parse_source_csv(
    handle: BinaryIO | TextIO,
    source_file: str,
    *,
    email_domain: str = "mvsu.edu",
) -> tuple[list[SourceRow], list[ParseIssue]]:
    rows: list[SourceRow] = []
    issues: list[ParseIssue] = []

    text = _open_text(handle)
    reader = csv.DictReader(text)
    if not reader.fieldnames:
        issues.append(ParseIssue(source_file, 0, "EMPTY_FILE", "CSV has no header row"))
        return rows, issues

    csv_format = detect_csv_format(reader.fieldnames)
    if csv_format is None:
        issues.append(
            ParseIssue(
                source_file,
                1,
                "MISSING_COLUMNS",
                "Unrecognized CSV format. Expected student columns "
                f"({', '.join(STUDENT_REQUIRED_COLUMNS)}) or staff columns "
                f"({', '.join(STAFF_REQUIRED_COLUMNS)}).",
            )
        )
        return rows, issues

    for line_number, raw in enumerate(reader, start=2):
        normalized_raw = {key: (value or "").strip() for key, value in raw.items()}
        student_id = (normalized_raw.get("ID") or "").strip()

        if csv_format == CsvFormat.STUDENT:
            fname = (normalized_raw.get("FNAME") or "").strip()
            lname = (normalized_raw.get("LNAME") or "").strip()
            term = (normalized_raw.get("TERM") or "").strip()
            assigned_email = (normalized_raw.get("SCHOOL") or "").strip()
        else:
            fname = (normalized_raw.get("FIRST_NAME") or "").strip()
            lname = (normalized_raw.get("LAST_NAME") or "").strip()
            term = ""
            assigned_email = (normalized_raw.get("EMAIL_ADDRESS") or "").strip()

        ucid = (normalized_raw.get("UCID") or "").strip()

        if not student_id:
            issues.append(ParseIssue(source_file, line_number, "MISSING_ID", "Row is missing ID", student_id))
            continue
        if not fname or not lname:
            issues.append(
                ParseIssue(
                    source_file,
                    line_number,
                    "MISSING_NAME",
                    "Row is missing first or last name",
                    student_id,
                )
            )
            continue

        rows.append(
            SourceRow(
                source_file=source_file,
                line_number=line_number,
                term=term,
                student_id=student_id,
                fname=fname,
                lname=lname,
                ucid=ucid,
                school_email=institutional_email(assigned_email, email_domain),
                csv_format=csv_format.value,
                raw=normalized_raw,
            )
        )

    return rows, issues


def summarize_batch_formats(rows: list[SourceRow]) -> dict[str, list[str]]:
    """Map csv_format -> ordered unique list of source file names."""
    formats: dict[str, list[str]] = {}
    for row in rows:
        files = formats.setdefault(row.csv_format, [])
        if row.source_file not in files:
            files.append(row.source_file)
    return formats


def dedupe_rows(rows: list[SourceRow]) -> tuple[list[SourceRow], list[ParseIssue]]:
    seen: set[str] = set()
    unique: list[SourceRow] = []
    issues: list[ParseIssue] = []

    for row in rows:
        if row.student_id in seen:
            issues.append(
                ParseIssue(
                    row.source_file,
                    row.line_number,
                    "DUPLICATE_IN_FILE",
                    "Duplicate ID in uploaded batch",
                    row.student_id,
                )
            )
            continue
        seen.add(row.student_id)
        unique.append(row)

    return unique, issues
