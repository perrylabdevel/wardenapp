"""Settings that belong to a person rather than to the install.

Three things shared the Settings screen and two of them were wrong for more
than one operator in opposite directions: chrome that should follow you between
machines and did not, and operational defaults that should *not* have followed
you into everyone else's session and did.

The test that matters here is the last group. A preference may narrow what an
operator does and never widen it — that is the same rule `write.execute`
enforces, seen from the other side, and the only failure in this file that is a
security bug rather than a cosmetic one.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.preferences import store
from app.preferences.store import (
    FORCE_DRY_RUN,
    OPERATIONAL_PATHS,
    PREFERENCE_PATHS,
    UI_PATHS,
    PreferenceError,
    effective_settings,
    for_current_operator,
    load_preferences,
    resolve,
    save_preferences,
)
from app.security.identity import Operator, reset_operator, set_operator
from app.security.permissions import ROLE_ADMIN, ROLE_OBSERVER, ROLE_OPERATOR
from tests.conftest_security import configure_auth, disable_auth, sign_in


@pytest.fixture(autouse=True)
def _isolated_preferences(tmp_path, monkeypatch):
    """Never write into the real data/preferences while testing."""
    target = tmp_path / "preferences"
    target.mkdir()
    monkeypatch.setattr(store, "preferences_dir", lambda: target)
    return target


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


# ---------------------------------------------------------------------------
# storage
# ---------------------------------------------------------------------------


def test_preferences_round_trip() -> None:
    save_preferences("oid-1", {"ui.density": "compact"})
    assert load_preferences("oid-1") == {"ui.density": "compact"}


def test_operators_do_not_see_each_others_preferences() -> None:
    save_preferences("oid-1", {"ui.density": "compact"})
    save_preferences("oid-2", {"ui.density": "comfortable"})
    assert load_preferences("oid-1")["ui.density"] == "compact"
    assert load_preferences("oid-2")["ui.density"] == "comfortable"


def test_preferences_are_keyed_on_object_id_not_upn(_isolated_preferences) -> None:
    """The UPN is the identifier about to change under us.

    The directory is mid-UPN-standardization, so keying on it would orphan
    everyone's setup exactly when the rename lands.
    """
    save_preferences("00000000-1111-2222-3333-444444444444", {"ui.density": "compact"})
    written = list(_isolated_preferences.glob("*.json"))
    assert [path.stem for path in written] == ["00000000-1111-2222-3333-444444444444"]


def test_a_null_value_clears_a_preference() -> None:
    """Distinct from storing the install's current value, which would freeze it."""
    save_preferences("oid-1", {"adsync.auto_sync_after_import": False})
    assert "adsync.auto_sync_after_import" in load_preferences("oid-1")
    save_preferences("oid-1", {"adsync.auto_sync_after_import": None})
    assert "adsync.auto_sync_after_import" not in load_preferences("oid-1")


def test_a_corrupt_preference_file_reads_as_no_preferences(_isolated_preferences) -> None:
    """Chrome must never be able to take the app down."""
    (_isolated_preferences / "oid-1.json").write_text("{not json", encoding="utf-8")
    assert load_preferences("oid-1") == {}


def test_an_unusable_object_id_is_refused(_isolated_preferences) -> None:
    """Validated, not sanitized — rewriting it would make two operators share a file."""
    for bad in ("", "   ", "../../etc/passwd", "a/b"):
        with pytest.raises(PreferenceError):
            save_preferences(bad, {"ui.density": "compact"})
    assert list(_isolated_preferences.glob("**/*.json")) == []


def test_the_write_is_atomic(_isolated_preferences) -> None:
    """A half-written file would read as 'no preferences' and reset someone's setup."""
    save_preferences("oid-1", {"ui.density": "compact"})
    save_preferences("oid-1", {"ui.theme": "slate"})
    stored = json.loads((_isolated_preferences / "oid-1.json").read_text(encoding="utf-8"))
    assert stored == {"ui.density": "compact", "ui.theme": "slate"}
    assert list(_isolated_preferences.glob(".*tmp*")) == []


# ---------------------------------------------------------------------------
# the rule: narrow, never widen
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path,widening",
    [
        ("adsync.auto_sync_after_import", True),
        ("import.allow_mixed_batch", True),
        (FORCE_DRY_RUN, False),
    ],
)
def test_a_preference_may_not_widen_what_an_operator_does(path: str, widening: bool) -> None:
    """The security boundary in this module.

    Turning auto-sync on for yourself would start a real AD Connect cycle the
    install has not asked for; permitting mixed batches would step around an
    admin decision. Both are only ever legal in the cautious direction, and the
    permissive value stays an install decision under settings.manage.
    """
    with pytest.raises(PreferenceError) as exc:
        save_preferences("oid-1", {path: widening})
    assert "narrow" in str(exc.value)


@pytest.mark.parametrize(
    "path,narrowing",
    [
        ("adsync.auto_sync_after_import", False),
        ("import.allow_mixed_batch", False),
        (FORCE_DRY_RUN, True),
    ],
)
def test_the_cautious_direction_is_allowed(path: str, narrowing: bool) -> None:
    assert save_preferences("oid-1", {path: narrowing})[path] is narrowing


def test_install_settings_are_not_preferences() -> None:
    """There is exactly one right value for domains.student.

    A per-person value for the directory's own description would not be a
    preference, it would be a second install.
    """
    for path in ("domains.student", "ous.staff", "licensing.student.sku_id", "adsync.host"):
        assert path not in PREFERENCE_PATHS
        with pytest.raises(PreferenceError):
            save_preferences("oid-1", {path: "anything"})


def test_operational_values_are_checked_the_way_the_global_endpoint_checks_them() -> None:
    """Otherwise a preference is a side door into a state config.yaml would reject."""
    with pytest.raises(PreferenceError):
        save_preferences("oid-1", {"import.default_batch_mode": "sideways"})
    with pytest.raises(PreferenceError):
        save_preferences("oid-1", {"adsync.default_policy": "sideways"})
    assert save_preferences("oid-1", {"adsync.default_policy": "initial"})


def test_chrome_is_size_limited() -> None:
    """These files are written from the browser by anyone with a session."""
    with pytest.raises(PreferenceError):
        save_preferences("oid-1", {"ui.custom_palettes": "x" * 100_000})


# ---------------------------------------------------------------------------
# resolution order
# ---------------------------------------------------------------------------


def test_resolution_order_is_operator_then_config_then_default() -> None:
    config = {"adsync": {"default_policy": "initial"}}
    assert resolve("oid-1", "adsync.default_policy", config) == "initial"

    save_preferences("oid-1", {"adsync.default_policy": "delta"})
    assert resolve("oid-1", "adsync.default_policy", config) == "delta"

    # Falls through to _PATH_DEFAULTS when neither the operator nor the file says.
    assert resolve("oid-2", "import.default_batch_mode", {}) == "strict"


def test_an_operator_with_no_preferences_gets_the_install_value() -> None:
    config = {"adsync": {"auto_sync_after_import": True}}
    assert resolve("oid-nobody", "adsync.auto_sync_after_import", config) is True


def test_outside_a_request_the_global_value_wins() -> None:
    """A background thread has nobody to have a preference."""
    save_preferences("oid-1", {"adsync.auto_sync_after_import": False})
    config = {"adsync": {"auto_sync_after_import": True}}
    assert for_current_operator("adsync.auto_sync_after_import", config) is True


def test_inside_a_request_the_operators_preference_wins() -> None:
    save_preferences("oid-1", {"adsync.auto_sync_after_import": False})
    config = {"adsync": {"auto_sync_after_import": True}}
    token = set_operator(Operator(object_id="oid-1", user_principal_name="a@mvsu.edu"))
    try:
        assert for_current_operator("adsync.auto_sync_after_import", config) is False
    finally:
        reset_operator(token)


def test_one_operators_preference_does_not_reach_another() -> None:
    """The confusing incident this whole workstream exists to prevent."""
    save_preferences("oid-1", {"adsync.auto_sync_after_import": False})
    config = {"adsync": {"auto_sync_after_import": True}}
    token = set_operator(Operator(object_id="oid-2", user_principal_name="b@mvsu.edu"))
    try:
        assert for_current_operator("adsync.auto_sync_after_import", config) is True
    finally:
        reset_operator(token)


def test_effective_settings_covers_every_preference_path() -> None:
    assert set(effective_settings("oid-1", {})) == set(PREFERENCE_PATHS)


def test_ui_and_operational_paths_do_not_overlap() -> None:
    """Chrome needs no permission thought; an operational default does."""
    assert UI_PATHS.isdisjoint(OPERATIONAL_PATHS)


# ---------------------------------------------------------------------------
# the endpoints
# ---------------------------------------------------------------------------


def test_preferences_need_only_a_session(client: TestClient) -> None:
    """Reading and writing your own preferences is not something to be trusted with."""
    csrf = sign_in(client, ROLE_OBSERVER)
    assert client.get("/api/preferences/me").status_code == 200
    response = client.put(
        "/api/preferences/me",
        json={"updates": {"ui.density": "compact"}},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    assert response.json()["preferences"]["ui.density"] == "compact"


def test_preferences_require_a_session(client: TestClient) -> None:
    assert client.get("/api/preferences/me").status_code == 401


def test_a_widening_preference_is_refused_over_http(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_ADMIN)
    response = client.put(
        "/api/preferences/me",
        json={"updates": {"adsync.auto_sync_after_import": True}},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 400
    assert "narrow" in response.json()["detail"]


def test_there_is_no_endpoint_for_reading_someone_elses_preferences() -> None:
    """Deliberate: an endpoint that can name a subject grows an exception later."""
    from app.security.permissions import ROUTE_PERMISSIONS

    subjects = [
        path
        for _, path in ROUTE_PERMISSIONS
        if path.startswith("/api/preferences") and path != "/api/preferences/me"
    ]
    assert subjects == []


def test_the_response_separates_what_is_set_from_what_is_effective(client: TestClient) -> None:
    """"I chose the install's value" and "I have not chosen" are different states."""
    csrf = sign_in(client, ROLE_ADMIN)
    client.put(
        "/api/preferences/me",
        json={"updates": {"adsync.default_policy": "initial"}},
        headers={"X-CSRF-Token": csrf},
    )
    body = client.get("/api/preferences/me").json()
    assert body["preferences"] == {"adsync.default_policy": "initial"}
    assert body["effective"]["adsync.default_policy"] == "initial"
    assert "adsync.default_policy" in body["global_defaults"]


# ---------------------------------------------------------------------------
# force_dry_run — the bonus that falls out
# ---------------------------------------------------------------------------


def test_force_dry_run_holds_a_full_operator_to_previews(client: TestClient) -> None:
    """A permission would be the wrong tool: the operator is asking for this.

    It is not the enforcement — write.execute is — but it lets someone with
    every grant opt into the Observer's guardrails for an afternoon, which is
    genuinely useful while people are learning the tool.
    """
    csrf = sign_in(client, ROLE_OPERATOR)
    live = {"actions": [], "dry_run": False}

    before = client.post("/api/ad/remediate", json=live, headers={"X-CSRF-Token": csrf})
    assert before.status_code != 409

    client.put(
        "/api/preferences/me",
        json={"updates": {FORCE_DRY_RUN: True}},
        headers={"X-CSRF-Token": csrf},
    )
    after = client.post("/api/ad/remediate", json=live, headers={"X-CSRF-Token": csrf})
    assert after.status_code == 409
    assert "force dry run" in after.json()["detail"]


def test_force_dry_run_refuses_rather_than_silently_downgrading(client: TestClient) -> None:
    """Forcing the field would report a preview as though it were the commit asked for."""
    csrf = sign_in(client, ROLE_OPERATOR)
    client.put(
        "/api/preferences/me",
        json={"updates": {FORCE_DRY_RUN: True}},
        headers={"X-CSRF-Token": csrf},
    )
    response = client.post(
        "/api/ad/remediate",
        json={"actions": [], "dry_run": False},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 409


def test_force_dry_run_leaves_previews_alone(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_OPERATOR)
    client.put(
        "/api/preferences/me",
        json={"updates": {FORCE_DRY_RUN: True}},
        headers={"X-CSRF-Token": csrf},
    )
    response = client.post(
        "/api/ad/remediate",
        json={"actions": [], "dry_run": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code != 409
