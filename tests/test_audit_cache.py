from __future__ import annotations

from app.services.ad_audit_service import AdAuditService, clear_caches


class _FakeClient:
    def __init__(self, counter):
        self.counter = counter

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def scan_users(self, search_base, *, exclude_machine_accounts=True):
        self.counter["calls"] += 1
        return [f"user-in-{search_base}"]


def _service_with_fake_client(monkeypatch, counter):
    # Bypass __init__ (which reads config.yaml / .env) — we only exercise the cache.
    svc = AdAuditService.__new__(AdAuditService)
    monkeypatch.setattr(svc, "_ad_client", lambda: _FakeClient(counter))
    return svc


def test_scan_cache_reuses_within_ttl(monkeypatch):
    clear_caches()
    counter = {"calls": 0}
    svc = _service_with_fake_client(monkeypatch, counter)

    svc._scan_users_cached("DC=mvsu,DC=edu", True, 600)
    svc._scan_users_cached("DC=mvsu,DC=edu", True, 600)
    assert counter["calls"] == 1  # second call served from cache


def test_scan_cache_keyed_by_base_and_flag(monkeypatch):
    clear_caches()
    counter = {"calls": 0}
    svc = _service_with_fake_client(monkeypatch, counter)

    svc._scan_users_cached("DC=a", True, 600)
    svc._scan_users_cached("DC=b", True, 600)  # different base -> new scan
    svc._scan_users_cached("DC=a", False, 600)  # different flag -> new scan
    assert counter["calls"] == 3


def test_scan_cache_disabled_with_zero_ttl(monkeypatch):
    clear_caches()
    counter = {"calls": 0}
    svc = _service_with_fake_client(monkeypatch, counter)

    svc._scan_users_cached("DC=a", True, 0)
    svc._scan_users_cached("DC=a", True, 0)
    assert counter["calls"] == 2  # no caching when ttl <= 0
