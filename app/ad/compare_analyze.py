from __future__ import annotations

from typing import Any

from app.ad.user_record import ADUserRecord, normalize_key
from app.transform.source_parser import SourceRow
from app.transform.names import display_name, normalize_school_email


def _normalize_id(value: str) -> str:
    return (value or "").strip().upper()


def _csv_finding(
    *,
    category: str,
    row: SourceRow,
    ad_user: ADUserRecord | None = None,
    details: str = "",
) -> dict[str, Any]:
    display = display_name(row.fname, row.lname)
    school_mail = row.school_email.strip()
    return {
        "status": category,
        "category": category,
        "duplicate_key": "",
        "duplicate_count": 0,
        "student_id": row.student_id,
        "given_name": row.fname,
        "surname": row.lname,
        "display_name": display,
        "sam_account_name": ad_user.sam_account_name if ad_user else "",
        "user_principal_name": ad_user.user_principal_name if ad_user else school_mail,
        "mail": ad_user.mail if ad_user else school_mail,
        "extension_attribute3": row.student_id,
        "extension_attribute9": row.ucid,
        "target_ou": ad_user.ou if ad_user else "",
        "distinguished_name": ad_user.dn if ad_user else "",
        "enabled": ad_user.enabled if ad_user else "",
        "last_logon": ad_user.last_logon.isoformat() if ad_user and ad_user.last_logon else "",
        "days_since_logon": ad_user.days_since_logon if ad_user and ad_user.days_since_logon is not None else "",
        "when_created": ad_user.when_created.isoformat() if ad_user and ad_user.when_created else "",
        "details": details,
        "messages": [details] if details else [],
        "flags": [],
        "source_file": row.source_file,
        "line_number": row.line_number,
    }


def _ad_only_finding(user: ADUserRecord, *, details: str) -> dict[str, Any]:
    return {
        "status": "AD_ONLY",
        "category": "AD_ONLY",
        "duplicate_key": "",
        "duplicate_count": 0,
        "student_id": user.extension_attribute3,
        "given_name": user.given_name,
        "surname": user.surname,
        "display_name": user.display_name,
        "sam_account_name": user.sam_account_name,
        "user_principal_name": user.user_principal_name,
        "mail": user.mail,
        "extension_attribute3": user.extension_attribute3,
        "extension_attribute9": user.extension_attribute9,
        "target_ou": user.ou,
        "distinguished_name": user.dn,
        "enabled": user.enabled,
        "last_logon": user.last_logon.isoformat() if user.last_logon else "",
        "days_since_logon": user.days_since_logon if user.days_since_logon is not None else "",
        "when_created": user.when_created.isoformat() if user.when_created else "",
        "details": details,
        "messages": [details] if details else [],
        "flags": [],
        "source_file": "",
        "line_number": "",
    }


def _index_ad_users(users: list[ADUserRecord]) -> tuple[dict[str, list[ADUserRecord]], dict[str, ADUserRecord]]:
    by_id: dict[str, list[ADUserRecord]] = {}
    by_mail: dict[str, ADUserRecord] = {}
    for user in users:
        ext3 = _normalize_id(user.extension_attribute3)
        if ext3:
            by_id.setdefault(ext3, []).append(user)
        for mail_value in (user.mail, user.user_principal_name):
            key = normalize_key(mail_value)
            if key and key not in by_mail:
                by_mail[key] = user
    return by_id, by_mail


def compare_source_to_ad(
    csv_rows: list[SourceRow],
    ad_users: list[ADUserRecord],
    *,
    domain: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    by_id, by_mail = _index_ad_users(ad_users)
    csv_ids = {_normalize_id(row.student_id) for row in csv_rows}
    findings: list[dict[str, Any]] = []

    for row in csv_rows:
        source_id = _normalize_id(row.student_id)
        school_email = normalize_school_email(row.school_email, domain) if row.school_email else ""
        matches = by_id.get(source_id, [])

        if len(matches) > 1:
            for user in matches:
                findings.append(
                    _csv_finding(
                        category="CSV_DUPLICATE_ID_IN_AD",
                        row=row,
                        ad_user=user,
                        details=f"source ID {row.student_id} matches {len(matches)} AD accounts",
                    )
                )
            continue

        if len(matches) == 1:
            user = matches[0]
            ad_mail = normalize_key(user.mail or user.user_principal_name)
            csv_mail = normalize_key(school_email)
            if csv_mail and ad_mail and csv_mail != ad_mail:
                findings.append(
                    _csv_finding(
                        category="CSV_ID_MAIL_MISMATCH",
                        row=row,
                        ad_user=user,
                        details=(
                            f"ID {row.student_id} in AD as {user.mail or user.user_principal_name}; "
                            f"CSV SCHOOL is {school_email}"
                        ),
                    )
                )
            else:
                findings.append(
                    _csv_finding(
                        category="CSV_MATCH",
                        row=row,
                        ad_user=user,
                        details=f"Student ID {row.student_id} found in AD",
                    )
                )
            continue

        if school_email:
            mail_user = by_mail.get(normalize_key(school_email))
            if mail_user:
                ad_id = mail_user.extension_attribute3 or "(empty)"
                findings.append(
                    _csv_finding(
                        category="CSV_MAIL_OTHER_ID",
                        row=row,
                        ad_user=mail_user,
                        details=(
                            f"CSV ID {row.student_id} not in AD; SCHOOL {school_email} belongs to AD ID {ad_id}"
                        ),
                    )
                )
                continue

        findings.append(
            _csv_finding(
                category="CSV_MISSING_AD",
                row=row,
                details=f"Student ID {row.student_id} not found in AD scan",
            )
        )

    for user in ad_users:
        ext3 = _normalize_id(user.extension_attribute3)
        if not ext3 or ext3 not in csv_ids:
            if ext3:
                findings.append(
                    _ad_only_finding(
                        user,
                        details=f"AD account with ID {user.extension_attribute3} not present in CSV",
                    )
                )

    summary: dict[str, int] = {"CSV_ROWS": len(csv_rows), "USERS_SCANNED": len(ad_users)}
    for row in findings:
        category = row.get("category", "UNKNOWN")
        summary[category] = summary.get(category, 0) + 1
    return findings, summary
