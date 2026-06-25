from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import BinaryIO, TextIO


REQUIRED_COLUMNS = ("ID", "FNAME", "LNAME", "UCID")


@dataclass
class ArgosRow:
    source_file: str
    line_number: int
    term: str
    student_id: str
    fname: str
    lname: str
    ucid: str
    school_email: str = ""
    raw: dict[str, str] = field(default_factory=dict)


@dataclass
class ParseIssue:
    source_file: str
    line_number: int
    code: str
    message: str
    student_id: str = ""


def _open_text(handle: BinaryIO | TextIO) -> TextIO:
    if isinstance(handle, io.TextIOWrapper):
        return handle
    return io.TextIOWrapper(handle, encoding="utf-8-sig", newline="")


def parse_argos_csv(handle: BinaryIO | TextIO, source_file: str) -> tuple[list[ArgosRow], list[ParseIssue]]:
    rows: list[ArgosRow] = []
    issues: list[ParseIssue] = []

    text = _open_text(handle)
    reader = csv.DictReader(text)
    if not reader.fieldnames:
        issues.append(ParseIssue(source_file, 0, "EMPTY_FILE", "CSV has no header row"))
        return rows, issues

    missing = [col for col in REQUIRED_COLUMNS if col not in reader.fieldnames]
    if missing:
        issues.append(
            ParseIssue(
                source_file,
                1,
                "MISSING_COLUMNS",
                f"Missing required columns: {', '.join(missing)}",
            )
        )
        return rows, issues

    for line_number, raw in enumerate(reader, start=2):
        student_id = (raw.get("ID") or "").strip()
        fname = (raw.get("FNAME") or "").strip()
        lname = (raw.get("LNAME") or "").strip()
        ucid = (raw.get("UCID") or "").strip()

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
            ArgosRow(
                source_file=source_file,
                line_number=line_number,
                term=(raw.get("TERM") or "").strip(),
                student_id=student_id,
                fname=fname,
                lname=lname,
                ucid=ucid,
                school_email=(raw.get("SCHOOL") or "").strip(),
                raw={key: (value or "").strip() for key, value in raw.items()},
            )
        )

    return rows, issues


def dedupe_rows(rows: list[ArgosRow]) -> tuple[list[ArgosRow], list[ParseIssue]]:
    seen: set[str] = set()
    unique: list[ArgosRow] = []
    issues: list[ParseIssue] = []

    for row in rows:
        if row.student_id in seen:
            issues.append(
                ParseIssue(
                    row.source_file,
                    row.line_number,
                    "DUPLICATE_IN_FILE",
                    "Duplicate student ID in uploaded batch",
                    row.student_id,
                )
            )
            continue
        seen.add(row.student_id)
        unique.append(row)

    return unique, issues
