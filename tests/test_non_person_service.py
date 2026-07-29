"""Service-level wiring of the non-person audit filter (issue #3) — no live LDAP/Graph."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.ad.user_record import ADUserRecord
from app.audit.logger import AuditLogger
from app.config import get_settings
from app.services.ad_audit_service import AdAuditService, clear_caches
from app.services.snapshot_service import SnapshotService, clear_snapshot_memory
from app.services.cloud_audit_service import CloudAuditService, clear_cloud_audit_cache

BASE = "DC=mvsu,DC=edu"
OLD = datetime.now(timezone.utc) - timedelta(days=900)


def _person() -> ADUserRecord:
    return ADUserRecord(
        dn="CN=Erin Hartley,OU=MVSU Students,DC=mvsu,DC=edu",
        ou="MVSU Students",
        sam_account_name="erin.hartley",
        user_principal_name="erin.hartley@mvsu.edu",
        mail="erin.hartley@mvsu.edu",
        extension_attribute3="201247742",
        extension_attribute9="",
        given_name="Erin",
        surname="Hartley",
        display_name="Erin Hartley",
        enabled=True,
        last_logon=OLD,
        when_created=OLD,
    )


def _service_account() -> ADUserRecord:
    return ADUserRecord(
        dn="CN=ILS_ANONYMOUS_USER,OU=User Accounts,DC=mvsu,DC=edu",
        ou="User Accounts",
        sam_account_name="ILS_ANONYMOUS_USER",
        user_principal_name="ils_anonymous_user@mvsu.edu",
        mail="ils_anonymous_user@mvsu.edu",
        extension_attribute3="",
        extension_attribute9="",
        given_name="",
        surname="",
        display_name="ILS Anonymous Account",
        enabled=True,
        last_logon=OLD,
        when_created=OLD,
    )


class _FakeClient:
    def __init__(self, users):
        self.users = users

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def scan_users(self, search_base, *, exclude_machine_accounts=True):
        return self.users


def _ad_service(monkeypatch, tmp_path, users, *, non_person: dict[str, Any]):
    svc = AdAuditService.__new__(AdAuditService)
    svc.config = {
        "ad": {"base_dn": BASE},
        "ad_audit": {
            "search_base": BASE,
            "stale_days": 365,
            "exclude_machine_accounts": True,
            "include_cloud_sign_in": False,
            "scan_cache_seconds": 0,
            "graph_cache_seconds": 0,
            "exclude_ous": [],
            "non_person": non_person,
        },
    }
    svc.audit = AuditLogger(tmp_path)
    monkeypatch.setattr(svc, "reload_config", lambda: None)
    monkeypatch.setattr(svc, "_ad_client", lambda: _FakeClient(users))
    # The audit reads the shared snapshot now, so the scan is stubbed there.
    # __new__ skipped __init__, so the service has to be attached by hand.
    svc.snapshot_service = SnapshotService.__new__(SnapshotService)
    snap = svc.snapshot_service
    snap.settings = get_settings()
    monkeypatch.setattr(snap, "reload_config", lambda: None)
    monkeypatch.setattr(snap, "_fetch_ad", lambda base, exclude: list(users))
    monkeypatch.setattr(snap, "_fetch_cloud", lambda: [])
    monkeypatch.setattr(snap, "_write", lambda snapshot: None)
    monkeypatch.setattr(snap, "_read", lambda: None)
    snap.config = svc.config
    return svc


def test_ad_audit_excludes_non_person_silently(monkeypatch, tmp_path):
    clear_caches()
    svc = _ad_service(monkeypatch, tmp_path, [_person(), _service_account()], non_person={"enabled": True})

    job = svc.run_audit()
    assert job.summary["USERS_SCANNED"] == 2
    assert job.summary["NON_PERSON_EXCLUDED"] == 1
    assert job.summary["STALE"] == 1  # only the person is stale-flagged
    assert all(row["sam_account_name"] != "ILS_ANONYMOUS_USER" for row in job.rows)
    assert any(
        issue["code"] == "NON_PERSON_FILTER" and "Excluded 1 non-person" in issue["message"]
        for issue in job.issues
    )


def test_ad_audit_report_mode_tags_non_person_rows(monkeypatch, tmp_path):
    clear_caches()
    svc = _ad_service(
        monkeypatch,
        tmp_path,
        [_person(), _service_account()],
        non_person={"enabled": True, "mode": "report"},
    )

    job = svc.run_audit()
    assert job.summary["NON_PERSON"] == 1
    assert "NON_PERSON_EXCLUDED" not in job.summary
    non_person_rows = [row for row in job.rows if row["category"] == "NON_PERSON"]
    assert len(non_person_rows) == 1
    assert non_person_rows[0]["sam_account_name"] == "ILS_ANONYMOUS_USER"
    assert non_person_rows[0]["actionable"] is False
    # NON_PERSON suppresses other hygiene categories for the same account.
    assert all(
        row["sam_account_name"] != "ILS_ANONYMOUS_USER"
        for row in job.rows
        if row["category"] not in {"NON_PERSON", "OU_SUMMARY"}
    )


def test_ad_audit_filter_disabled_keeps_service_rows(monkeypatch, tmp_path):
    clear_caches()
    svc = _ad_service(monkeypatch, tmp_path, [_person(), _service_account()], non_person={"enabled": False})

    job = svc.run_audit()
    assert "NON_PERSON_EXCLUDED" not in job.summary
    assert job.summary["STALE"] == 2


def _cloud_service(monkeypatch, tmp_path, raw_users, *, non_person: dict[str, Any]):
    svc = CloudAuditService.__new__(CloudAuditService)
    svc.config = {}
    svc.audit = AuditLogger(tmp_path)
    svc.audit_cfg = {"stale_days": 365, "non_person": non_person}
    svc.cloud_cfg = {"enabled": True, "cloud_only": True, "include_stale_onmicrosoft": False}
    svc.onmicrosoft_domain = "mvsu.onmicrosoft.com"
    monkeypatch.setattr(svc, "reload_config", lambda: None)
    monkeypatch.setattr(
        svc,
        "_load_graph_audit_cache",
        lambda *, refresh: {"active": raw_users, "deleted": []},
    )
    return svc


def _raw_cloud_users() -> list[dict[str, Any]]:
    created = (datetime.now(timezone.utc) - timedelta(days=900)).isoformat()
    return [
        {
            "id": "guid-person",
            "displayName": "Erin Hartley",
            "givenName": "Erin",
            "surname": "Hartley",
            "mail": "erin.hartley@mvsu.edu",
            "userPrincipalName": "erin.hartley@mvsu.edu",
            "accountEnabled": True,
            "onPremisesSyncEnabled": False,
            "createdDateTime": created,
        },
        {
            "id": "guid-svc",
            "displayName": "SQL Backup",
            "mail": "sqlbackup@mvsu.edu",
            "userPrincipalName": "sqlbackup@mvsu.edu",
            "accountEnabled": True,
            "onPremisesSyncEnabled": False,
            "createdDateTime": created,
        },
    ]


def test_cloud_audit_excludes_non_person_silently(monkeypatch, tmp_path):
    clear_cloud_audit_cache()
    svc = _cloud_service(monkeypatch, tmp_path, _raw_cloud_users(), non_person={"enabled": True})

    job = svc.run_audit()
    assert job.summary["USERS_SCANNED"] == 2
    assert job.summary["NON_PERSON_EXCLUDED"] == 1
    assert all(row.get("cloud_id") != "guid-svc" for row in job.rows)
    assert any(issue["code"] == "NON_PERSON_FILTER" for issue in job.issues)


def test_cloud_audit_report_mode_tags_non_person_rows(monkeypatch, tmp_path):
    clear_cloud_audit_cache()
    svc = _cloud_service(
        monkeypatch, tmp_path, _raw_cloud_users(), non_person={"enabled": True, "mode": "report"}
    )

    job = svc.run_audit()
    assert job.summary["NON_PERSON"] == 1
    rows = [row for row in job.rows if row["category"] == "NON_PERSON"]
    assert len(rows) == 1
    assert rows[0]["cloud_id"] == "guid-svc"
    assert rows[0]["actionable"] is False
