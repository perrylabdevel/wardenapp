from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.ad.audit_analyze import analyze_users
from app.ad.audit_analyze import non_person_finding as ad_non_person_finding
from app.ad.user_record import ADUserRecord
from app.transform.cloud_audit_analyze import CloudUserRecord
from app.transform.cloud_audit_analyze import non_person_finding as cloud_non_person_finding
from app.transform.person_classify import (
    EXPLICIT_SERVICE,
    LIKELY_NON_PERSON,
    LIKELY_PERSON,
    UNKNOWN,
    NonPersonConfig,
    classify_ad_user,
    classify_cloud_user,
    parse_non_person_config,
    partition_ad_users,
    partition_cloud_users,
)


def _ad_user(
    *,
    dn: str = "CN=X,OU=MVSU Students,DC=mvsu,DC=edu",
    sam: str = "erin.hartley",
    upn: str = "",
    mail: str = "erin.hartley@mvsu.edu",
    given: str = "Erin",
    surname: str = "Hartley",
    display: str = "Erin Hartley",
    ext1: str = "",
    ext3: str = "201247742",
    enabled: bool = True,
    last_logon: datetime | None = None,
    when_created: datetime | None = None,
) -> ADUserRecord:
    return ADUserRecord(
        dn=dn,
        ou="MVSU Students",
        sam_account_name=sam,
        user_principal_name=upn or mail,
        mail=mail,
        extension_attribute3=ext3,
        extension_attribute9="",
        given_name=given,
        surname=surname,
        display_name=display,
        enabled=enabled,
        last_logon=last_logon,
        when_created=when_created,
        extension_attribute1=ext1,
    )


def _cloud_user(
    *,
    cloud_id: str = "guid-1",
    display: str = "Erin Hartley",
    mail: str = "erin.hartley@mvsu.edu",
    upn: str = "",
    sam: str = "",
) -> CloudUserRecord:
    return CloudUserRecord(
        cloud_id=cloud_id,
        display_name=display,
        mail=mail,
        user_principal_name=upn or mail,
        enabled=True,
        when_created=None,
        last_sign_in=None,
        on_premises_sync_enabled=False,
        on_premises_dn="",
        on_premises_sam=sam,
        proxy_addresses=(),
    )


def _cfg(**kwargs) -> NonPersonConfig:
    defaults = {"enabled": True}
    defaults.update(kwargs)
    return NonPersonConfig(**defaults)


# ---------- Tier 0 — explicit rules ----------


def test_normal_student_is_person() -> None:
    result = classify_ad_user(_ad_user(), _cfg())
    assert result.likelihood == LIKELY_PERSON
    assert result.is_person


def test_ext1_service_is_explicit_service() -> None:
    result = classify_ad_user(_ad_user(ext1="Service"), _cfg())
    assert result.likelihood == EXPLICIT_SERVICE
    assert not result.is_person


def test_ext3_service_prefix_is_explicit_service() -> None:
    result = classify_ad_user(_ad_user(ext3="SERVICE:backup-job"), _cfg())
    assert result.likelihood == EXPLICIT_SERVICE


def test_sam_denylist_is_explicit_service() -> None:
    user = _ad_user(sam="AAD", mail="AAD@mvsu.edu", given="", surname="", display="AAD", ext3="")
    result = classify_ad_user(user, _cfg(sam_denylist=("aad",)))
    assert result.likelihood == EXPLICIT_SERVICE
    assert "denylisted" in result.reason


def test_service_ou_is_explicit_service() -> None:
    user = _ad_user(dn="CN=SQLService,OU=Services Accounts,DC=mvsu,DC=edu")
    result = classify_ad_user(user, _cfg(service_ous=("OU=Services Accounts,DC=mvsu,DC=edu",)))
    assert result.likelihood == EXPLICIT_SERVICE


# ---------- Tier 1 — name/identity alignment ----------


def test_aad_without_denylist_is_non_person() -> None:
    user = _ad_user(sam="AAD", mail="AAD@mvsu.edu", given="", surname="", display="AAD", ext3="")
    result = classify_ad_user(user, _cfg())
    assert result.likelihood == LIKELY_NON_PERSON


def test_ils_anonymous_user_is_non_person() -> None:
    user = _ad_user(
        sam="ILS_ANONYMOUS_USER",
        mail="ils_anonymous_user@mvsu.edu",
        given="",
        surname="",
        display="ILS Anonymous Account",
        ext3="",
    )
    result = classify_ad_user(user, _cfg())
    assert result.likelihood == LIKELY_NON_PERSON


def test_compound_first_name_is_person() -> None:
    user = _ad_user(
        sam="mary.smith",
        mail="mary.smith@mvsu.edu",
        given="Mary Jane",
        surname="Smith",
        display="Mary Jane Smith",
    )
    assert classify_ad_user(user, _cfg()).likelihood == LIKELY_PERSON


def test_empty_names_sqlbackup_is_non_person() -> None:
    user = _ad_user(sam="sqlbackup", mail="sqlbackup@mvsu.edu", given="", surname="", display="", ext3="")
    result = classify_ad_user(user, _cfg())
    assert result.likelihood == LIKELY_NON_PERSON
    assert "no person name tokens" in result.reason


def test_name_identity_misalignment_is_non_person() -> None:
    user = _ad_user(sam="jdoe", mail="jdoe@mvsu.edu", given="Jane", surname="Smith", display="Jane Smith")
    result = classify_ad_user(user, _cfg())
    assert result.likelihood == LIKELY_NON_PERSON
    assert "align" in result.reason


def test_initial_plus_last_sam_still_aligns() -> None:
    user = _ad_user(sam="jsmith", mail="jsmith@mvsu.edu", given="Jane", surname="Smith", display="Jane Smith")
    assert classify_ad_user(user, _cfg()).likelihood == LIKELY_PERSON


def test_mononym_with_real_given_name_is_unknown_and_kept() -> None:
    user = _ad_user(sam="cher", mail="cher@mvsu.edu", given="Cher", surname="", display="Cher")
    result = classify_ad_user(user, _cfg())
    assert result.likelihood == UNKNOWN
    assert result.is_person


# ---------- Vendor pattern ----------


def test_vendor_ext3_with_human_name_kept_by_default() -> None:
    user = _ad_user(ext3="VENDOR:erin.hartley")
    result = classify_ad_user(user, _cfg())
    assert result.likelihood == LIKELY_PERSON
    assert "vendor" in result.reason.lower()


def test_vendor_ext3_excluded_when_configured() -> None:
    user = _ad_user(ext3="VENDOR:erin.hartley")
    result = classify_ad_user(user, _cfg(treat_vendor_as_person=False))
    assert result.likelihood == LIKELY_NON_PERSON


# ---------- Tier 2 — pattern denylist + strict mode ----------


def test_tier2_only_match_kept_when_not_strict() -> None:
    user = _ad_user(
        sam="test.account",
        mail="test.account@mvsu.edu",
        given="Test",
        surname="Account",
        display="Test Account",
    )
    result = classify_ad_user(user, _cfg(strict=False))
    assert result.likelihood == UNKNOWN
    assert result.is_person


def test_tier2_only_match_excluded_in_strict_mode() -> None:
    user = _ad_user(
        sam="test.account",
        mail="test.account@mvsu.edu",
        given="Test",
        surname="Account",
        display="Test Account",
    )
    result = classify_ad_user(user, _cfg(strict=True))
    assert result.likelihood == LIKELY_NON_PERSON


def test_tier2_with_no_given_surname_is_non_person_even_lenient() -> None:
    user = _ad_user(
        sam="payroll.service",
        mail="payroll.service@mvsu.edu",
        given="",
        surname="",
        display="Payroll Service",
        ext3="",
    )
    assert classify_ad_user(user, _cfg(strict=False)).likelihood == LIKELY_NON_PERSON


# ---------- Allowlist + require_ext3 ----------


def test_allowlisted_sam_is_person() -> None:
    user = _ad_user(sam="sqlbackup", mail="sqlbackup@mvsu.edu", given="", surname="", display="", ext3="")
    result = classify_ad_user(user, _cfg(allowlist=("sqlbackup",)))
    assert result.likelihood == LIKELY_PERSON
    assert "allowlisted" in result.reason


def test_require_ext3_excludes_person_without_ext3() -> None:
    user = _ad_user(ext3="")
    assert classify_ad_user(user, _cfg()).is_person
    result = classify_ad_user(user, _cfg(require_ext3_for_person=True))
    assert result.likelihood == LIKELY_NON_PERSON


def test_require_ext3_does_not_override_allowlist() -> None:
    user = _ad_user(ext3="")
    cfg = _cfg(require_ext3_for_person=True, allowlist=("erin.hartley",))
    assert classify_ad_user(user, cfg).likelihood == LIKELY_PERSON


# ---------- Cloud adapter ----------


def test_cloud_human_display_name_is_person() -> None:
    assert classify_cloud_user(_cloud_user(), _cfg()).likelihood == LIKELY_PERSON


def test_cloud_service_mailbox_is_non_person() -> None:
    user = _cloud_user(display="SQL Backup", mail="sqlbackup@mvsu.edu", cloud_id="guid-2")
    assert classify_cloud_user(user, _cfg()).likelihood == LIKELY_NON_PERSON


def test_cloud_id_allowlist_forces_person() -> None:
    user = _cloud_user(display="SQL Backup", mail="sqlbackup@mvsu.edu", cloud_id="guid-2")
    result = classify_cloud_user(user, _cfg(allowlist=("guid-2",)))
    assert result.likelihood == LIKELY_PERSON


# ---------- Config parsing ----------


def test_parse_non_person_config_defaults() -> None:
    cfg = parse_non_person_config({})
    assert cfg.enabled is False
    assert cfg.mode == "exclude"
    assert cfg.strict is False
    assert "anonymous" in cfg.name_denylist_substrings


def test_parse_non_person_config_from_yaml_block() -> None:
    cfg = parse_non_person_config(
        {
            "non_person": {
                "enabled": True,
                "mode": "REPORT",
                "strict": True,
                "sam_denylist": ["AAD", " ILS_ANONYMOUS_USER "],
                "name_denylist_substrings": "anonymous, service account",
                "vendor_ext3_prefixes": ["VENDOR:"],
            }
        }
    )
    assert cfg.enabled is True
    assert cfg.mode == "report"
    assert cfg.strict is True
    assert cfg.sam_denylist == ("AAD", "ILS_ANONYMOUS_USER")
    assert cfg.name_denylist_substrings == ("anonymous", "service account")
    assert cfg.vendor_ext3_prefixes == ("VENDOR:",)


def test_parse_non_person_config_invalid_mode_falls_back_to_exclude() -> None:
    cfg = parse_non_person_config({"non_person": {"mode": "drop-everything"}})
    assert cfg.mode == "exclude"


# ---------- Partition + analyze integration ----------


def test_partition_disabled_returns_everything() -> None:
    users = [_ad_user(), _ad_user(sam="AAD", given="", surname="", display="AAD", ext3="")]
    included, excluded = partition_ad_users(users, NonPersonConfig(enabled=False))
    assert len(included) == 2
    assert excluded == []


def test_filtered_service_account_produces_no_stale_finding() -> None:
    old = datetime.now(timezone.utc) - timedelta(days=900)
    person = _ad_user(last_logon=old, when_created=old)
    service = _ad_user(
        sam="ILS_ANONYMOUS_USER",
        mail="ils_anonymous_user@mvsu.edu",
        given="",
        surname="",
        display="ILS Anonymous Account",
        ext3="",
        last_logon=old,
        when_created=old,
    )
    included, excluded = partition_ad_users([person, service], _cfg())
    assert included == [person]
    assert len(excluded) == 1

    findings, summary = analyze_users(included, stale_days=365)
    stale_sams = {row["sam_account_name"] for row in findings if row["category"] == "STALE"}
    assert stale_sams == {"erin.hartley"}
    assert summary["STALE"] == 1


def test_partition_cloud_users_excludes_service_mailboxes() -> None:
    person = _cloud_user()
    service = _cloud_user(display="Conference Room", mail="confroom@mvsu.edu", cloud_id="guid-3")
    included, excluded = partition_cloud_users([person, service], _cfg())
    assert included == [person]
    assert excluded[0][0] is service
    assert not excluded[0][1].is_person


# ---------- Report-mode finding rows ----------


def test_ad_non_person_finding_row_shape() -> None:
    user = _ad_user(sam="AAD", given="", surname="", display="AAD", ext3="")
    row = ad_non_person_finding(user, reason="no person name tokens", likelihood=LIKELY_NON_PERSON)
    assert row["category"] == "NON_PERSON"
    assert row["status"] == "NON_PERSON"
    assert row["actionable"] is False
    assert row["person_classification"] == LIKELY_NON_PERSON
    assert "no person name tokens" in row["details"]
    assert row["sam_account_name"] == "AAD"


def test_cloud_non_person_finding_row_shape() -> None:
    user = _cloud_user(display="SQL Backup", mail="sqlbackup@mvsu.edu", cloud_id="guid-2")
    row = cloud_non_person_finding(user, reason="deny pattern 'sql'", likelihood=LIKELY_NON_PERSON)
    assert row["category"] == "NON_PERSON"
    assert row["actionable"] is False
    assert row["cloud_id"] == "guid-2"
    assert row["person_classification"] == LIKELY_NON_PERSON
