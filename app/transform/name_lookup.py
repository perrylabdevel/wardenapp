"""Paste name list → AD account lookup (docs/FUTURE-NAME-LOOKUP.md, issue #2).

Pure parsing + matching logic — no LDAP calls in this module. The service
layer feeds either a cached AD scan (``list[ADUserRecord]``) or a per-query
LDAP candidate set into the same matcher, so both modes classify identically:
``FOUND`` / ``NOT_FOUND`` / ``AMBIGUOUS`` / ``PARSE_ERROR``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.ad.user_record import ADUserRecord
from app.transform.names import (
    build_sam_account_base,
    compound_name_flags,
    name_tokens,
    normalize_name,
)

MAX_LISTED_CANDIDATES = 5

# Email reply boilerplate — lines that are clearly not names.
_BOILERPLATE_PREFIXES = (
    ">",
    "from:",
    "to:",
    "cc:",
    "bcc:",
    "subject:",
    "sent:",
    "date:",
    "fw:",
    "fwd:",
    "re:",
)
_BULLET_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s+")
_EMAIL_RE = re.compile(r"^[\w.'%+\-]+@[\w\-]+(?:\.[\w\-]+)+$")
_ANGLE_EMAIL_RE = re.compile(r"^(?P<name>[^<>]*?)\s*<(?P<email>[^<>\s]+@[^<>\s]+)>$")
# Campus ID: V-prefixed or 9-digit numeric (source export / paste-list compatible).
_CAMPUS_ID_RE = re.compile(r"^(?:V\d+|\d{9})$", re.IGNORECASE)
_ID_SUFFIX_RE = re.compile(r"^(?P<name>.+)-(?P<id>(?:V\d+|\d{9}))$", re.IGNORECASE)
_ID_PARENS_RE = re.compile(r"^(?P<name>.+?)\s*\(\s*(?P<id>(?:V\d+|\d{9}))\s*\)$", re.IGNORECASE)
_ID_TRAILING_RE = re.compile(r"^(?P<name>.+?)[\t ]+(?P<id>(?:V\d+|\d{9}))$", re.IGNORECASE)
# Strong multi-name delimiters: ; | tab, spaced slash, " and " / " & ".
_STRONG_DELIMITER_RE = re.compile(r";|\||\t|\s+/\s+|\s+(?:and|&)\s+", re.IGNORECASE)


@dataclass
class NameLookupQuery:
    line_number: int
    raw_line: str
    segment: str
    given_name: str = ""
    surname: str = ""
    display_name_guess: str = ""
    email: str = ""
    student_id: str = ""
    parse_flags: list[str] = field(default_factory=list)
    parse_confidence: str = "high"  # high | medium | low
    parse_error: str = ""


# ---------- parsing ----------


def _norm_ext3(value: str) -> str:
    return (value or "").strip().upper()


def _extract_campus_id(text: str) -> tuple[str, str, str]:
    """Pull a trailing campus ID off a segment. Returns (name_text, id, flag)."""
    stripped = text.strip()
    if not stripped:
        return "", "", ""
    if _CAMPUS_ID_RE.match(stripped):
        return "", stripped, "CAMPUS_ID_ONLY"
    for pattern, flag in (
        (_ID_SUFFIX_RE, "CAMPUS_ID_SUFFIX"),
        (_ID_PARENS_RE, "CAMPUS_ID_PARENS"),
        (_ID_TRAILING_RE, "CAMPUS_ID_TRAILING"),
    ):
        match = pattern.match(stripped)
        if match:
            return match.group("name").strip(), match.group("id").strip(), flag
    return stripped, "", ""


def _is_name_like(text: str) -> bool:
    stripped = normalize_name(text)
    if not stripped or not any(ch.isalpha() for ch in stripped):
        return False
    return all(ch.isalpha() or ch in " .'-" for ch in stripped)


def _token_count(text: str) -> int:
    return len(name_tokens(text))


def _dedupe_flags(flags: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for flag in flags:
        if flag and flag not in seen:
            seen.add(flag)
            ordered.append(flag)
    return ordered


def _error_query(
    line_number: int, raw_line: str, segment: str, message: str, *, flags: list[str] | None = None
) -> NameLookupQuery:
    return NameLookupQuery(
        line_number=line_number,
        raw_line=raw_line,
        segment=segment,
        parse_flags=_dedupe_flags(flags or []),
        parse_confidence="low",
        parse_error=message,
    )


def _person_query(
    line_number: int,
    raw_line: str,
    segment: str,
    given: str,
    surname: str,
    *,
    email: str = "",
    student_id: str = "",
    flags: list[str] | None = None,
    confidence: str = "high",
) -> NameLookupQuery:
    given = normalize_name(given)
    surname = normalize_name(surname)
    all_flags = [*(flags or []), *compound_name_flags(given, surname)]
    return NameLookupQuery(
        line_number=line_number,
        raw_line=raw_line,
        segment=segment,
        given_name=given,
        surname=surname,
        display_name_guess=f"{given} {surname}".strip() or student_id,
        email=email,
        student_id=student_id,
        parse_flags=_dedupe_flags(all_flags),
        parse_confidence=confidence,
    )


def _parse_person(
    line_number: int,
    raw_line: str,
    segment: str,
    *,
    flags: list[str] | None = None,
    confidence: str = "high",
) -> NameLookupQuery:
    """Parse a comma-free segment as a single person (email forms included)."""
    text = segment.strip()
    flags = list(flags or [])
    email = ""

    match = _ANGLE_EMAIL_RE.match(text)
    if match:
        email = match.group("email").strip().lower()
        text = match.group("name").strip().strip('"').strip()
        flags.append("EMAIL_PROVIDED")
    elif _EMAIL_RE.match(text):
        email = text.lower()
        text = ""
        flags.append("EMAIL_ONLY")

    text, student_id, id_flag = _extract_campus_id(text)
    if id_flag:
        flags.append(id_flag)

    if student_id and not text and not email:
        return NameLookupQuery(
            line_number=line_number,
            raw_line=raw_line,
            segment=segment,
            student_id=student_id,
            display_name_guess=student_id,
            parse_flags=_dedupe_flags(flags),
            parse_confidence=confidence,
        )

    if email and not text:
        if "EMAIL_ONLY" not in flags:
            flags.append("EMAIL_ONLY")
        return NameLookupQuery(
            line_number=line_number,
            raw_line=raw_line,
            segment=segment,
            display_name_guess=email,
            email=email,
            student_id=student_id,
            parse_flags=_dedupe_flags(flags),
            parse_confidence=confidence,
        )

    if not _is_name_like(text):
        if email:
            flags.append("EMAIL_ONLY")
            return NameLookupQuery(
                line_number=line_number,
                raw_line=raw_line,
                segment=segment,
                display_name_guess=email,
                email=email,
                student_id=student_id,
                parse_flags=_dedupe_flags(flags),
                parse_confidence=confidence,
            )
        if student_id:
            return NameLookupQuery(
                line_number=line_number,
                raw_line=raw_line,
                segment=segment,
                student_id=student_id,
                display_name_guess=student_id,
                parse_flags=_dedupe_flags(flags),
                parse_confidence=confidence,
            )
        return _error_query(
            line_number, raw_line, segment, "Not a name (letters, spaces, hyphens, apostrophes only)", flags=flags
        )

    tokens = name_tokens(text)
    if len(tokens) < 2:
        if student_id:
            return NameLookupQuery(
                line_number=line_number,
                raw_line=raw_line,
                segment=segment,
                student_id=student_id,
                display_name_guess=student_id,
                parse_flags=_dedupe_flags([*flags, "PARSE_LOW_CONFIDENCE"]),
                parse_confidence="low",
            )
        return _error_query(
            line_number,
            raw_line,
            segment,
            "Single token — need at least first and last name",
            flags=flags,
        )
    return _person_query(
        line_number,
        raw_line,
        segment,
        " ".join(tokens[:-1]),
        tokens[-1],
        email=email,
        student_id=student_id,
        flags=flags,
        confidence=confidence,
    )


def _parse_segment(
    line_number: int,
    raw_line: str,
    segment: str,
    *,
    flags: list[str] | None = None,
) -> list[NameLookupQuery]:
    """Parse one strong-delimited segment into one or more queries (comma logic)."""
    flags = list(flags or [])
    parts = [part.strip() for part in segment.split(",") if part.strip()]

    if not parts:
        return []
    if len(parts) == 1:
        return [_parse_person(line_number, raw_line, parts[0], flags=flags)]

    if len(parts) == 2:
        # "John Smith, Mary Jane Williams" — both sides look like full First … Last
        # names → two people (flagged, low confidence). Otherwise "Last, First".
        if all(_token_count(part) >= 2 and _is_name_like(part) for part in parts):
            person_flags = [*flags, "MULTI_ON_LINE", "AMBIGUOUS_PARSE"]
            return [
                _parse_person(line_number, raw_line, part, flags=person_flags, confidence="low")
                for part in parts
            ]
        if not all(_is_name_like(part) for part in parts):
            return [_parse_person(line_number, raw_line, " ".join(parts), flags=flags, confidence="low")]
        return [
            _person_query(
                line_number,
                raw_line,
                segment,
                parts[1],
                parts[0],
                flags=[*flags, "LAST_COMMA_FIRST"],
            )
        ]

    # 3+ comma parts.
    if all(_token_count(part) >= 2 and _is_name_like(part) for part in parts):
        # Comma-separated list of full names.
        person_flags = [*flags, "MULTI_ON_LINE", "AMBIGUOUS_PARSE"]
        return [
            _parse_person(line_number, raw_line, part, flags=person_flags, confidence="low")
            for part in parts
        ]
    if len(parts) % 2 == 0 and all(_is_name_like(part) for part in parts):
        # Repeated "Last, First" groups: Smith, John, Williams, Mary Jane.
        person_flags = [*flags, "MULTI_ON_LINE", "LAST_COMMA_FIRST"]
        return [
            _person_query(
                line_number,
                raw_line,
                f"{parts[i]}, {parts[i + 1]}",
                parts[i + 1],
                parts[i],
                flags=person_flags,
                confidence="medium",
            )
            for i in range(0, len(parts), 2)
        ]
    # Odd count / failed validation — do not guess a split; treat as one person.
    return [
        _parse_person(
            line_number,
            raw_line,
            " ".join(parts),
            flags=[*flags, "PARSE_LOW_CONFIDENCE"],
            confidence="low",
        )
    ]


def parse_names_text(
    text: str,
    *,
    max_lines: int = 200,
    max_names_per_line: int = 10,
) -> list[NameLookupQuery]:
    """Parse pasted text into name lookup queries. Raises ValueError on size limits."""
    lines = (text or "").splitlines()
    non_empty = [line for line in lines if line.strip()]
    if len(non_empty) > max_lines:
        raise ValueError(f"Too many lines: {len(non_empty)} (max {max_lines})")

    queries: list[NameLookupQuery] = []
    for line_number, original in enumerate(lines, start=1):
        line = original.strip()
        if not line:
            continue
        if line.lower().startswith(_BOILERPLATE_PREFIXES):
            continue
        line = _BULLET_RE.sub("", line)

        segments = [part.strip() for part in _STRONG_DELIMITER_RE.split(line) if part.strip()]
        if not segments:
            queries.append(_error_query(line_number, line, line, "No name found on line"))
            continue
        seg_flags = ["MULTI_ON_LINE"] if len(segments) > 1 else []

        line_queries: list[NameLookupQuery] = []
        for segment in segments:
            line_queries.extend(_parse_segment(line_number, line, segment, flags=seg_flags))
        if len(line_queries) > max_names_per_line:
            queries.append(
                _error_query(
                    line_number,
                    line,
                    line,
                    f"{len(line_queries)} names on one line (max {max_names_per_line})",
                )
            )
            continue
        queries.extend(line_queries)
    return queries


# ---------- matching ----------


def _norm(value: str) -> str:
    return " ".join(normalize_name(value or "").casefold().split())


def _norm_token(token: str) -> str:
    return token.casefold().strip(".'")


def _first_token(value: str) -> str:
    tokens = name_tokens(value or "")
    return _norm_token(tokens[0]) if tokens else ""


def _last_token(value: str) -> str:
    tokens = name_tokens(value or "")
    return _norm_token(tokens[-1]) if tokens else ""


@dataclass
class NameMatchIndex:
    records: list[ADUserRecord]
    by_identity: dict[str, list[ADUserRecord]]
    by_ext3: dict[str, list[ADUserRecord]]
    by_given_sn: dict[tuple[str, str], list[ADUserRecord]]
    by_display: dict[str, list[ADUserRecord]]
    by_sam: dict[str, list[ADUserRecord]]


def build_match_index(records: list[ADUserRecord]) -> NameMatchIndex:
    by_identity: dict[str, list[ADUserRecord]] = {}
    by_ext3: dict[str, list[ADUserRecord]] = {}
    by_given_sn: dict[tuple[str, str], list[ADUserRecord]] = {}
    by_display: dict[str, list[ADUserRecord]] = {}
    by_sam: dict[str, list[ADUserRecord]] = {}
    for user in records:
        seen_identity: set[str] = set()
        for value in (user.mail, user.user_principal_name):
            key = _norm(value)
            if key and key not in seen_identity:
                seen_identity.add(key)
                by_identity.setdefault(key, []).append(user)
        ext3 = _norm_ext3(user.extension_attribute3)
        if ext3:
            by_ext3.setdefault(ext3, []).append(user)
        given = _norm(user.given_name)
        surname = _norm(user.surname)
        if given and surname:
            by_given_sn.setdefault((given, surname), []).append(user)
        display = _norm(user.display_name)
        if display:
            by_display.setdefault(display, []).append(user)
        sam = (user.sam_account_name or "").strip().casefold()
        if sam:
            by_sam.setdefault(sam, []).append(user)
    return NameMatchIndex(
        records=list(records),
        by_identity=by_identity,
        by_ext3=by_ext3,
        by_given_sn=by_given_sn,
        by_display=by_display,
        by_sam=by_sam,
    )


def _candidate_dict(user: ADUserRecord) -> dict[str, Any]:
    return {
        "display_name": user.display_name,
        "given_name": user.given_name,
        "surname": user.surname,
        "extension_attribute3": user.extension_attribute3,
        "sam_account_name": user.sam_account_name,
        "mail": user.mail,
        "user_principal_name": user.user_principal_name,
        "target_ou": user.ou,
        "enabled": user.enabled,
        "distinguished_name": user.dn,
    }


def _build_row(
    query: NameLookupQuery,
    *,
    status: str,
    match_tier: str = "",
    user: ADUserRecord | None = None,
    candidates: list[ADUserRecord] | None = None,
    details: str = "",
) -> dict[str, Any]:
    candidates = candidates or []
    return {
        "line_number": query.line_number,
        "raw_line": query.raw_line,
        "segment": query.segment,
        "status": status,
        "category": status,
        "match_tier": match_tier,
        "parse_flags": list(query.parse_flags),
        "parse_confidence": query.parse_confidence,
        "given_name": query.given_name,
        "surname": query.surname,
        "display_name": query.display_name_guess,
        "query_email": query.email,
        "query_student_id": query.student_id,
        "ad_display_name": user.display_name if user else "",
        "ad_given_name": user.given_name if user else "",
        "ad_surname": user.surname if user else "",
        "extension_attribute3": user.extension_attribute3 if user else "",
        "sam_account_name": user.sam_account_name if user else "",
        "mail": user.mail if user else "",
        "user_principal_name": user.user_principal_name if user else "",
        "target_ou": user.ou if user else "",
        "enabled": user.enabled if user else "",
        "distinguished_name": user.dn if user else "",
        "candidate_count": len(candidates),
        "candidates": [_candidate_dict(c) for c in candidates[:MAX_LISTED_CANDIDATES]],
        "details": details,
    }


def _is_scan_candidate(query: NameLookupQuery, user: ADUserRecord) -> bool:
    q_first = _first_token(query.given_name)
    q_last = _last_token(query.surname)
    if not q_first or not q_last:
        return False
    u_first = _first_token(user.given_name) or _first_token(user.display_name)
    u_last = _last_token(user.surname) or _last_token(user.display_name)
    return q_first == u_first and q_last == u_last


def _join_details(notes: list[str], detail: str) -> str:
    parts = [*notes, detail] if detail else list(notes)
    return "; ".join(part for part in parts if part)


def match_query(query: NameLookupQuery, index: NameMatchIndex) -> dict[str, Any]:
    """Classify one query against an index of AD records (match tiers per design doc)."""
    if query.parse_error:
        return _build_row(query, status="PARSE_ERROR", details=query.parse_error)

    notes: list[str] = []

    # Tier 0 — email / UPN from the pasted line.
    if query.email:
        hits = index.by_identity.get(_norm(query.email), [])
        if len(hits) == 1:
            return _build_row(query, status="FOUND", match_tier="email", user=hits[0], details="exact mail/UPN")
        if len(hits) > 1:
            return _build_row(
                query,
                status="AMBIGUOUS",
                match_tier="email",
                candidates=hits,
                details=f"{len(hits)} accounts share mail/UPN {query.email}",
            )
        if not (query.given_name and query.surname):
            return _build_row(
                query,
                status="NOT_FOUND",
                match_tier="email",
                details=f"No account with mail/UPN {query.email}",
            )
        notes.append(f"email {query.email} not in AD — fell back to name match")

    # Tier 0.5 — campus ID (extensionAttribute3) when pasted with or without a name.
    if query.student_id:
        hits = index.by_ext3.get(_norm_ext3(query.student_id), [])
        if len(hits) == 1:
            user = hits[0]
            id_notes = list(notes)
            if query.given_name and query.surname:
                if _norm(query.given_name) != _norm(user.given_name) or _norm(query.surname) != _norm(
                    user.surname
                ):
                    id_notes.append("parsed name differs from AD givenName+sn")
            return _build_row(
                query,
                status="FOUND",
                match_tier="extension_attribute3",
                user=user,
                details=_join_details(id_notes, "exact extensionAttribute3"),
            )
        if len(hits) > 1:
            return _build_row(
                query,
                status="AMBIGUOUS",
                match_tier="extension_attribute3",
                candidates=hits,
                details=_join_details(
                    notes, f"{len(hits)} accounts share extensionAttribute3 {query.student_id}"
                ),
            )
        if not (query.given_name and query.surname):
            return _build_row(
                query,
                status="NOT_FOUND",
                match_tier="extension_attribute3",
                details=_join_details(notes, f"No account with extensionAttribute3 {query.student_id}"),
            )
        notes.append(f"ID {query.student_id} not in AD — fell back to name match")

    # Tier 1 — exact givenName + sn (full compound strings, normalized).
    hits = index.by_given_sn.get((_norm(query.given_name), _norm(query.surname)), [])
    if len(hits) == 1:
        return _build_row(
            query,
            status="FOUND",
            match_tier="exact_given_sn",
            user=hits[0],
            details=_join_details(notes, "exact givenName+sn"),
        )
    if len(hits) > 1:
        return _build_row(
            query,
            status="AMBIGUOUS",
            match_tier="exact_given_sn",
            candidates=hits,
            details=_join_details(notes, f"{len(hits)} accounts with the same givenName+sn"),
        )

    # Tier 2 — exact displayName.
    hits = index.by_display.get(_norm(query.display_name_guess), [])
    if len(hits) == 1:
        return _build_row(
            query,
            status="FOUND",
            match_tier="exact_display_name",
            user=hits[0],
            details=_join_details(notes, "exact displayName"),
        )
    if len(hits) > 1:
        return _build_row(
            query,
            status="AMBIGUOUS",
            match_tier="exact_display_name",
            candidates=hits,
            details=_join_details(notes, f"{len(hits)} accounts with the same displayName"),
        )

    # Tier 3 — derived sAMAccountName (import rules: primary first.primary last).
    try:
        derived_sam = build_sam_account_base(query.given_name, query.surname)
    except ValueError:
        derived_sam = ""
    if derived_sam:
        hits = index.by_sam.get(derived_sam, [])
        if len(hits) == 1:
            return _build_row(
                query,
                status="FOUND",
                match_tier="derived_sam",
                user=hits[0],
                details=_join_details(notes, f"derived sAMAccountName {derived_sam}"),
            )
        if len(hits) > 1:
            return _build_row(
                query,
                status="AMBIGUOUS",
                match_tier="derived_sam",
                candidates=hits,
                details=_join_details(notes, f"{len(hits)} accounts with sAMAccountName {derived_sam}"),
            )

    # Tier 4 — candidate scan on primary first token + last surname token.
    candidates = [user for user in index.records if _is_scan_candidate(query, user)]
    if len(candidates) == 1:
        return _build_row(
            query,
            status="FOUND",
            match_tier="candidate_scan",
            user=candidates[0],
            details=_join_details(notes, "single first/last token match"),
        )
    if len(candidates) > 1:
        shown = min(len(candidates), MAX_LISTED_CANDIDATES)
        note = f"{len(candidates)} candidate accounts by first/last token"
        if len(candidates) > MAX_LISTED_CANDIDATES:
            note += f" (showing first {shown})"
        return _build_row(
            query,
            status="AMBIGUOUS",
            match_tier="candidate_scan",
            candidates=candidates,
            details=_join_details(notes, note),
        )

    return _build_row(query, status="NOT_FOUND", details=_join_details(notes, "No match in scope"))


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, int]:
    summary: dict[str, int] = {}
    for row in rows:
        status = row.get("status", "UNKNOWN")
        summary[status] = summary.get(status, 0) + 1
    return summary


def match_queries(
    queries: list[NameLookupQuery], records: list[ADUserRecord]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Cached-scan mode: match every query against one in-memory AD record list."""
    index = build_match_index(records)
    rows = [match_query(query, index) for query in queries]
    return rows, summarize_rows(rows)


# ---------- targeted LDAP fallback ----------


def _ldap_escape(value: str) -> str:
    return (
        value.replace("\\", "\\5c")
        .replace("*", "\\2a")
        .replace("(", "\\28")
        .replace(")", "\\29")
        .replace("\x00", "\\00")
    )


def build_ldap_candidate_filter(query: NameLookupQuery, *, exclude_machine_accounts: bool = True) -> str:
    """LDAP filter fetching every account the tiered matcher could match for one query."""
    if query.parse_error:
        return ""
    clauses: list[str] = []
    if query.email:
        escaped = _ldap_escape(query.email)
        clauses.append(f"(mail={escaped})")
        clauses.append(f"(userPrincipalName={escaped})")
    if query.student_id:
        clauses.append(f"(extensionAttribute3={_ldap_escape(query.student_id)})")
    if query.given_name and query.surname:
        given = _ldap_escape(query.given_name)
        surname = _ldap_escape(query.surname)
        clauses.append(f"(&(givenName={given})(sn={surname}))")
        if query.display_name_guess:
            clauses.append(f"(displayName={_ldap_escape(query.display_name_guess)})")
        try:
            derived_sam = build_sam_account_base(query.given_name, query.surname)
        except ValueError:
            derived_sam = ""
        if derived_sam:
            clauses.append(f"(sAMAccountName={_ldap_escape(derived_sam)})")
        first = name_tokens(query.given_name)[0].strip(".'")
        last = name_tokens(query.surname)[-1].strip(".'")
        if first and last:
            clauses.append(f"(&(givenName={_ldap_escape(first)}*)(sn=*{_ldap_escape(last)}))")
    if not clauses:
        return ""
    person = "(objectCategory=person)(objectClass=user)"
    if exclude_machine_accounts:
        person += "(!(sAMAccountName=*$))"
    return f"(&{person}(|{''.join(clauses)}))"
