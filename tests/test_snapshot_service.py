from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.ad.user_record import ADUserRecord
from app.services.snapshot_service import (
    SIGN_IN_NEVER,
    SIGN_IN_SEEN,
    SIGN_IN_UNMATCHED,
    SNAPSHOT_FORMAT,
    DirectorySnapshot,
    SnapshotService,
    clear_snapshot_memory,
    record_from_dict,
    record_to_dict,
)

LIVE_OU = "OU=DirsyncTesting OU,DC=mvsu,DC=edu"
NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def _clean_memory():
    clear_snapshot_memory()
    yield
    clear_snapshot_memory()


def _record(cn: str, *, last_logon: datetime | None = None, mail: str = "") -> ADUserRecord:
    local = cn.lower().replace(" ", ".")
    return ADUserRecord(
        dn=f"CN={cn},{LIVE_OU}",
        ou=LIVE_OU,
        sam_account_name=local,
        user_principal_name=f"{local}@mvsu.edu",
        mail=mail or f"{local}@mvsu.edu",
        extension_attribute3="200845026",
        extension_attribute9="",
        given_name=cn.split(" ")[0],
        surname=cn.split(" ")[-1],
        display_name=cn,
        enabled=True,
        last_logon=last_logon,
        when_created=NOW - timedelta(days=900),
    )


def _cloud(
    *, on_prem_dn: str = "", upn: str = "", sign_in: datetime | None = None
) -> dict:
    return {
        "id": "guid",
        "userPrincipalName": upn,
        "mail": upn,
        "onPremisesDistinguishedName": on_prem_dn,
        "signInActivity": (
            {"lastSignInDateTime": sign_in.isoformat().replace("+00:00", "Z")} if sign_in else None
        ),
    }


def _snapshot(ad_users, cloud_users, *, cloud_ok=True) -> DirectorySnapshot:
    return DirectorySnapshot(
        captured_at=NOW,
        search_base="DC=mvsu,DC=edu",
        ad_users=list(ad_users),
        cloud_users=list(cloud_users),
        sources={
            "ad": {"ok": True, "count": len(ad_users), "error": ""},
            "m365": {"ok": cloud_ok, "count": len(cloud_users), "error": ""},
        },
    )


# --- joining AD to M365 ----------------------------------------------------


def test_join_prefers_the_on_prem_dn() -> None:
    """Entra maintains this link itself; UPN matching is the weaker fallback."""
    user = _record("Ashley Easton")
    right = _cloud(on_prem_dn=user.dn, upn="someone.else@mvsu.edu")
    wrong = _cloud(on_prem_dn="", upn=user.user_principal_name)
    snap = _snapshot([user], [wrong, right])
    assert snap.cloud_for(user) is right


def test_join_falls_back_to_upn_then_mail() -> None:
    user = _record("Ashley Easton", mail="ashley.alias@mvsu.edu")
    by_mail = _cloud(upn="ashley.alias@mvsu.edu")
    snap = _snapshot([user], [by_mail])
    assert snap.cloud_for(user) is by_mail


def test_join_is_case_insensitive_on_the_dn() -> None:
    user = _record("Ashley Easton")
    cloud = _cloud(on_prem_dn=user.dn.upper())
    assert _snapshot([user], [cloud]).cloud_for(user) is cloud


# --- the three sign-in states ---------------------------------------------


def test_cloud_sign_in_wins_when_it_is_more_recent() -> None:
    """The case that started this: idle in AD, signing in to M365 daily."""
    user = _record("Web Only", last_logon=NOW - timedelta(days=400))
    cloud = _cloud(on_prem_dn=user.dn, sign_in=NOW - timedelta(days=1))
    fact = _snapshot([user], [cloud]).sign_in_for(user)
    assert fact.state == SIGN_IN_SEEN
    assert fact.source == "m365"
    assert fact.days == 1


def test_ad_sign_in_wins_when_it_is_more_recent() -> None:
    user = _record("On Prem", last_logon=NOW - timedelta(days=2))
    cloud = _cloud(on_prem_dn=user.dn, sign_in=NOW - timedelta(days=90))
    fact = _snapshot([user], [cloud]).sign_in_for(user)
    assert fact.source == "ad"
    assert fact.days == 2


def test_no_cloud_object_is_distinct_from_never_signed_in() -> None:
    """Collapsing these would hide the best hint about which duplicate is dead."""
    unsynced = _record("Never Synced")
    synced_idle = _record("Synced Idle")
    snap = _snapshot([unsynced, synced_idle], [_cloud(on_prem_dn=synced_idle.dn)])
    assert snap.sign_in_for(unsynced).state == SIGN_IN_UNMATCHED
    assert snap.sign_in_for(synced_idle).state == SIGN_IN_NEVER


def test_without_cloud_data_nothing_is_reported_as_unmatched() -> None:
    """An AD-only snapshot must not claim accounts are missing from M365."""
    user = _record("Someone")
    snap = _snapshot([user], [], cloud_ok=False)
    assert snap.has_cloud is False
    assert snap.sign_in_for(user).state == SIGN_IN_NEVER


# --- round trip ------------------------------------------------------------


def test_record_survives_a_round_trip() -> None:
    user = _record("Ashley Easton", last_logon=NOW - timedelta(days=3))
    restored = record_from_dict(record_to_dict(user))
    assert restored.dn == user.dn
    assert restored.enabled == user.enabled
    assert restored.last_logon is not None
    assert abs((restored.last_logon - user.last_logon).total_seconds()) < 1


def test_snapshot_survives_a_round_trip_with_its_indexes() -> None:
    user = _record("Ashley Easton")
    snap = _snapshot([user], [_cloud(on_prem_dn=user.dn, sign_in=NOW)])
    restored = DirectorySnapshot.from_dict(snap.to_dict())
    assert restored is not None
    assert restored.cloud_for(restored.ad_users[0]) is not None
    assert restored.sign_in_for(restored.ad_users[0]).state == SIGN_IN_SEEN


def test_a_snapshot_from_an_older_format_is_discarded() -> None:
    raw = _snapshot([_record("A")], []).to_dict()
    raw["format"] = SNAPSHOT_FORMAT - 1
    assert DirectorySnapshot.from_dict(raw) is None


# --- correcting a snapshot after a write ----------------------------------


def test_deleted_accounts_are_dropped_without_a_rescan() -> None:
    keep, drop = _record("Keep"), _record("Drop")
    snap = _snapshot([keep, drop], [_cloud(on_prem_dn=drop.dn)])
    captured = snap.captured_at

    assert snap.drop_accounts([drop.dn]) == 1
    assert [u.dn for u in snap.ad_users] == [keep.dn]
    assert snap.cloud_users == []
    # Still the same observation, minus what is provably gone.
    assert snap.captured_at == captured


def test_dropping_is_case_insensitive_and_ignores_unknowns() -> None:
    keep = _record("Keep")
    snap = _snapshot([keep], [])
    assert snap.drop_accounts([keep.dn.upper()]) == 1
    assert snap.drop_accounts(["CN=Nobody,DC=mvsu,DC=edu"]) == 0
    assert snap.drop_accounts([]) == 0


# --- storage ---------------------------------------------------------------


def _service(tmp_path, monkeypatch) -> SnapshotService:
    service = SnapshotService.__new__(SnapshotService)
    service.settings = type("S", (), {"azure_tenant_id": "t"})()
    service.config = {"paths": {"snapshots": "snap"}}
    service.reload_config = lambda: None
    monkeypatch.setattr("app.services.snapshot_service.project_root", lambda: tmp_path)
    return service


def test_store_writes_latest_and_a_dated_copy(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path, monkeypatch)
    service.store(_snapshot([_record("A")], []))

    latest = tmp_path / "snap" / "latest.json"
    assert latest.exists()
    assert json.loads(latest.read_text())["format"] == SNAPSHOT_FORMAT
    assert len(list((tmp_path / "snap").glob("snapshot-*.json"))) == 1


def test_current_reads_from_disk_after_a_restart(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path, monkeypatch)
    service.store(_snapshot([_record("A")], []))

    clear_snapshot_memory()  # the process restarted; disk is all that is left
    restored = service.current()
    assert restored is not None
    assert len(restored.ad_users) == 1


def test_a_corrupt_snapshot_does_not_break_the_read(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path, monkeypatch)
    service.store(_snapshot([_record("A")], []))
    clear_snapshot_memory()
    (tmp_path / "snap" / "latest.json").write_text("{not json", encoding="utf-8")
    assert service.current() is None


def test_history_is_pruned(tmp_path, monkeypatch) -> None:
    import app.services.snapshot_service as module

    service = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(module, "HISTORY_LIMIT", 3)
    for minute in range(5):
        snap = _snapshot([_record("A")], [])
        snap.captured_at = NOW + timedelta(minutes=minute)
        service.store(snap)
    assert len(list((tmp_path / "snap").glob("snapshot-*.json"))) == 3


def test_forget_accounts_persists_the_correction(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path, monkeypatch)
    keep, drop = _record("Keep"), _record("Drop")
    service.store(_snapshot([keep, drop], []))

    assert service.forget_accounts([drop.dn]) == 1
    clear_snapshot_memory()
    reloaded = service.current()
    assert [u.dn for u in reloaded.ad_users] == [keep.dn]


# --- corrections a retire makes -------------------------------------------


def test_retire_marks_disabled_and_follows_the_move() -> None:
    """The two facts the duplicate screens sort on: enabled, and which OU."""
    user = _record("Ashley Kingsbury")
    snap = _snapshot([user], [])
    moved_dn = "CN=Ashley Kingsbury,OU=DISABLED,DC=mvsu,DC=edu"

    assert snap.apply_disable(user.dn, moved_dn) is True
    updated = snap.ad_users[0]
    assert updated.enabled is False
    assert updated.dn == moved_dn
    assert "DISABLED" in updated.ou


def test_retire_without_a_move_keeps_the_dn() -> None:
    user = _record("Stayed Put")
    snap = _snapshot([user], [])
    assert snap.apply_disable(user.dn, "") is True
    assert snap.ad_users[0].dn == user.dn
    assert snap.ad_users[0].enabled is False


def test_retiring_an_unknown_account_changes_nothing() -> None:
    snap = _snapshot([_record("A")], [])
    assert snap.apply_disable("CN=Nobody,DC=mvsu,DC=edu", "") is False
    assert snap.ad_users[0].enabled is True


def test_mark_disabled_persists(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path, monkeypatch)
    user = _record("Ashley Kingsbury")
    service.store(_snapshot([user], []))
    moved = "CN=Ashley Kingsbury,OU=DISABLED,DC=mvsu,DC=edu"

    assert service.mark_disabled([(user.dn, moved)]) == 1
    clear_snapshot_memory()
    assert service.current().ad_users[0].dn == moved


def test_sign_in_by_identity_keeps_the_latest_per_address() -> None:
    """The audit analyzer wants one date per identity, not per cloud object."""
    old = _cloud(upn="shared@mvsu.edu", sign_in=NOW - timedelta(days=30))
    new = _cloud(upn="shared@mvsu.edu", sign_in=NOW - timedelta(days=1))
    lookup = _snapshot([], [old, new]).sign_in_by_identity()
    assert (NOW - lookup["shared@mvsu.edu"]).days == 1
