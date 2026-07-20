from __future__ import annotations

import pytest

from app.ad.user_record import ADUserRecord
from app.audit.logger import AuditLogger
from app.services.ad_audit_service import AdAuditService, clear_caches

BASE = "DC=mvsu,DC=edu"


def _user(**kwargs) -> ADUserRecord:
    defaults = {
        "dn": "CN=John Smith,OU=MVSU Students,DC=mvsu,DC=edu",
        "ou": "MVSU Students",
        "sam_account_name": "john.smith",
        "user_principal_name": "john.smith@mvsu.edu",
        "mail": "john.smith@mvsu.edu",
        "extension_attribute3": "201247742",
        "extension_attribute9": "",
        "given_name": "John",
        "surname": "Smith",
        "display_name": "John Smith",
        "enabled": True,
        "last_logon": None,
        "when_created": None,
    }
    defaults.update(kwargs)
    return ADUserRecord(**defaults)


class _FakeClient:
    """LDAP stand-in — counts scans and targeted searches; no real LDAP."""

    def __init__(self, counter, users):
        self.counter = counter
        self.users = users

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def scan_users(self, search_base, *, exclude_machine_accounts=True):
        self.counter["scan"] += 1
        return self.users

    def search_user_records(self, search_filter, *, search_base=None, limit=50):
        self.counter["search"] += 1
        self.counter["filters"].append(search_filter)
        return self.users


def _service(monkeypatch, tmp_path, counter, users, *, name_lookup_cfg=None):
    # Bypass __init__ (reads config.yaml / .env) — inject config, audit dir, and client.
    svc = AdAuditService.__new__(AdAuditService)
    svc.config = {
        "ad": {"base_dn": BASE},
        "ad_audit": {
            "search_base": BASE,
            "exclude_machine_accounts": True,
            "scan_cache_seconds": 600,
        },
        "name_lookup": name_lookup_cfg if name_lookup_cfg is not None else {"enabled": True},
    }
    svc.audit = AuditLogger(tmp_path)
    monkeypatch.setattr(svc, "reload_config", lambda: None)
    monkeypatch.setattr(svc, "_ad_client", lambda: _FakeClient(counter, users))
    return svc


def _counter():
    return {"scan": 0, "search": 0, "filters": []}


def test_lookup_reuses_fresh_scan_cache(monkeypatch, tmp_path):
    clear_caches()
    counter = _counter()
    svc = _service(monkeypatch, tmp_path, counter, [_user()])

    # Prime the shared audit scan cache (as a prior AD audit would).
    svc._scan_users_cached(BASE, True, 600)
    assert counter["scan"] == 1

    job = svc.run_name_lookup("John Smith\nCarlos Mendez")
    assert counter["scan"] == 1  # no second scan
    assert counter["search"] == 0  # no targeted LDAP either
    assert job.run_type == "name_lookup"
    assert job.dry_run is False
    assert job.summary["FOUND"] == 1
    assert job.summary["NOT_FOUND"] == 1
    assert job.summary["QUERIES"] == 2
    assert job.summary["USERS_SCANNED"] == 1
    assert any("cached AD scan" in issue["message"] for issue in job.issues)


def test_lookup_falls_back_to_targeted_ldap_when_cache_stale(monkeypatch, tmp_path):
    clear_caches()
    counter = _counter()
    svc = _service(monkeypatch, tmp_path, counter, [_user()])

    job = svc.run_name_lookup("John Smith\nCarlos Mendez")
    assert counter["scan"] == 0  # never a full scan
    assert counter["search"] == 2  # one targeted lookup per parsed name
    assert all("(objectCategory=person)" in f for f in counter["filters"])
    assert job.summary["FOUND"] == 1
    assert job.summary["NOT_FOUND"] == 1
    assert any("targeted LDAP" in issue["message"] for issue in job.issues)


def test_lookup_skips_ldap_for_parse_error_rows(monkeypatch, tmp_path):
    clear_caches()
    counter = _counter()
    svc = _service(monkeypatch, tmp_path, counter, [_user()])

    job = svc.run_name_lookup("Madonna")
    assert counter["search"] == 0  # empty filter → no LDAP round-trip
    assert job.summary == {"PARSE_ERROR": 1, "QUERIES": 1}


def test_lookup_ignores_cache_when_disabled(monkeypatch, tmp_path):
    clear_caches()
    counter = _counter()
    svc = _service(monkeypatch, tmp_path, counter, [_user()])
    svc._scan_users_cached(BASE, True, 600)

    svc.run_name_lookup("John Smith", use_scan_cache=False)
    assert counter["search"] == 1  # bypassed the fresh cache on request


def test_lookup_persists_job_with_csv_reports(monkeypatch, tmp_path):
    clear_caches()
    counter = _counter()
    svc = _service(monkeypatch, tmp_path, counter, [_user()])
    svc._scan_users_cached(BASE, True, 600)

    job = svc.run_name_lookup("John Smith")
    loaded = svc.audit.load_job(job.job_id)
    assert loaded is not None
    assert loaded.run_type == "name_lookup"
    assert loaded.rows[0]["status"] == "FOUND"

    results_csv = (tmp_path / f"{job.job_id}-results.csv").read_text(encoding="utf-8-sig")
    assert "match_tier" in results_csv
    assert "exact_given_sn" in results_csv
    assert "201247742" in results_csv


def test_lookup_disabled_in_config_raises(monkeypatch, tmp_path):
    clear_caches()
    svc = _service(monkeypatch, tmp_path, _counter(), [_user()], name_lookup_cfg={"enabled": False})
    with pytest.raises(ValueError, match="disabled"):
        svc.run_name_lookup("John Smith")


def test_lookup_empty_text_raises(monkeypatch, tmp_path):
    clear_caches()
    svc = _service(monkeypatch, tmp_path, _counter(), [_user()])
    with pytest.raises(ValueError, match="No names"):
        svc.run_name_lookup("\n\n> quoted\n")


def test_lookup_respects_max_lines_config(monkeypatch, tmp_path):
    clear_caches()
    svc = _service(
        monkeypatch,
        tmp_path,
        _counter(),
        [_user()],
        name_lookup_cfg={"enabled": True, "max_lines": 2},
    )
    with pytest.raises(ValueError, match="Too many lines"):
        svc.run_name_lookup("A One\nB Two\nC Three")
