from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.transform.source_parser import SourceRow, CsvFormat

#: A pasted line is a display name followed by a campus ID.
#:
#: The separator is a hyphen *or* whitespace, because both turn up in practice:
#: "Tyler Crowell-V00191090" is what this was written for, and
#: "Abdul-Rashid Zaman V00196905" is what the roster exports people actually
#: paste. Requiring one of them would mean a find-and-replace before every
#: import, which is friction with nothing on the other side of it.
#:
#: `.+` stays greedy on purpose. It anchors to the *last* separator that leaves a
#: valid ID, so a hyphenated surname survives: "Te'Lana Lee-Ross-V00196073"
#: splits after "Lee-Ross", not after "Te'Lana".
_ID_SUFFIX_RE = re.compile(r"^(?P<name>.+)[\s-]+(?P<id>(?:V\d+|\d{9}))$", re.IGNORECASE)


#: A campus ID anywhere in a line, rather than anchored to its end.
#:
#: `_ID_SUFFIX_RE` above wants "name then ID", which is the shape people type.
#: What arrives pasted out of a mail or a Word table is a row of columns —
#: surname, first, middle, ID — and sometimes just a column of bare IDs. For
#: picking accounts out of the directory the surrounding columns do not matter
#: at all, so this looks for the ID wherever it sits and ignores the rest.
_ID_ANYWHERE_RE = re.compile(r"\b(?:V\d{6,}|\d{9})\b", re.IGNORECASE)


def extract_campus_ids(text: str) -> tuple[list[str], list[str]]:
    """Every campus ID in some pasted text, and the lines that held none.

    Order is preserved and duplicates dropped, so a list pasted twice does not
    select an account twice. The unmatched lines are returned rather than
    discarded: a row that quietly failed to parse is the difference between
    "this student has no account" and "I never looked them up", and only one of
    those is worth acting on.
    """
    seen: set[str] = set()
    ids: list[str] = []
    unmatched: list[str] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        found = _ID_ANYWHERE_RE.findall(line)
        if not found:
            unmatched.append(line)
            continue
        for value in found:
            campus_id = value.strip().upper()
            if campus_id in seen:
                continue
            seen.add(campus_id)
            ids.append(campus_id)
    return ids, unmatched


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
            error=(
                "Line must end with a campus ID - either V followed by digits, "
                "or a 9-digit number. A space or a hyphen may separate it from "
                "the name, e.g. 'Tyler Crowell V00191090'."
            ),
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
