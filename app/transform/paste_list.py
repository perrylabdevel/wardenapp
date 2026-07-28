from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.transform.source_parser import SourceRow, CsvFormat

_ID_SUFFIX_RE = re.compile(r"^(?P<name>.+)-(?P<id>(?:V\d+|\d{9}))$", re.IGNORECASE)


@dataclass
class PasteListLine:
    line_number: int
    raw_line: str
    given_name: str = ""
    surname: str = ""
    student_id: str = ""
    parse_flags: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.student_id)


def _split_display_name(display_name: str) -> tuple[str, str, list[str]]:
    tokens = [part for part in re.split(r"\s+", display_name.strip()) if part]
    flags: list[str] = []
    if len(tokens) < 2:
        raise ValueError("Name must include given name and surname")
    given_name = " ".join(tokens[:-1])
    surname = tokens[-1]
    if "-" in surname:
        flags.append("COMPOUND_SURNAME")
    return given_name, surname, flags


def parse_paste_list_line(line_number: int, raw_line: str) -> PasteListLine:
    text = raw_line.strip()
    if not text:
        return PasteListLine(line_number=line_number, raw_line=raw_line, error="empty")

    match = _ID_SUFFIX_RE.match(text)
    if not match:
        return PasteListLine(
            line_number=line_number,
            raw_line=raw_line,
            error="Line must end with -{ID} (V digits or 9-digit numeric ID)",
        )

    display_name = match.group("name").strip()
    student_id = match.group("id").strip()
    try:
        given_name, surname, flags = _split_display_name(display_name)
    except ValueError as exc:
        return PasteListLine(
            line_number=line_number,
            raw_line=raw_line,
            student_id=student_id,
            error=str(exc),
        )

    return PasteListLine(
        line_number=line_number,
        raw_line=raw_line,
        given_name=given_name,
        surname=surname,
        student_id=student_id,
        parse_flags=flags,
    )


def parse_paste_list(text: str) -> tuple[list[SourceRow], list[dict[str, str]]]:
    rows: list[SourceRow] = []
    issues: list[dict[str, str]] = []

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        parsed = parse_paste_list_line(line_number, raw_line)
        if not parsed.ok:
            issues.append(
                {
                    "line_number": str(parsed.line_number),
                    "message": parsed.error or "Parse error",
                    "raw_line": parsed.raw_line,
                }
            )
            continue
        rows.append(
            SourceRow(
                source_file="paste_list",
                line_number=parsed.line_number,
                term="",
                student_id=parsed.student_id,
                fname=parsed.given_name,
                lname=parsed.surname,
                ucid="",
                school_email="",
                csv_format=CsvFormat.STUDENT.value,
                raw={"paste_line": parsed.raw_line},
            )
        )

    return rows, issues
