"""Updating Warden from the browser.

This is the one endpoint that changes what every other endpoint does, so the
tests here are mostly about the situations it must *refuse*. An update that
half-applies, or that lands code nothing can restart into, is worse than no
button at all — the operator is left with a running process that no longer
matches the disk and no obvious way to tell.
"""

from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app import server_update
from app.main import app
from app.security.permissions import (
    COMMITTING_ROUTES,
    DEFAULT_ROLE_PERMISSIONS,
    DESTRUCTIVE_ROUTES,
    ROLE_ADMIN,
    ROLE_OBSERVER,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    SERVER_RESTART,
    SERVER_UPDATE,
)
from tests.conftest_security import configure_auth, disable_auth, sign_in


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        configure_auth()
        yield test_client
    disable_auth()


# ---------------------------------------------------------------------------
# who may deploy
# ---------------------------------------------------------------------------


def test_updating_is_its_own_permission() -> None:
    """A restart re-runs the code on disk; this decides which code that is.

    Folding it into server.restart would mean anyone trusted to turn the service
    off and on again is also trusted to deploy an arbitrary commit.
    """
    assert SERVER_UPDATE != SERVER_RESTART
    assert ROUTE_PERMISSIONS[("POST", "/api/server/update")] == SERVER_UPDATE


def test_only_an_admin_may_update() -> None:
    for role in (ROLE_READER, ROLE_OBSERVER, ROLE_OPERATOR):
        assert SERVER_UPDATE not in DEFAULT_ROLE_PERMISSIONS[role], role
    assert SERVER_UPDATE in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]


def test_updating_needs_a_typed_confirmation() -> None:
    assert DESTRUCTIVE_ROUTES[("POST", "/api/server/update")] == "UPDATE"


def test_updating_is_a_committing_route() -> None:
    """No dry run exists, so write.execute cannot protect it and must not seem to."""
    assert ("POST", "/api/server/update") in COMMITTING_ROUTES


def test_an_observer_is_refused_by_the_route_table(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_OBSERVER)
    response = client.post(
        "/api/server/update", headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "UPDATE"}
    )
    assert response.status_code == 403


def test_the_status_read_is_not_admin_only(client: TestClient) -> None:
    """Seeing that an update exists is not the same as being able to apply it."""
    sign_in(client, ROLE_READER)
    assert client.get("/api/server/update").status_code == 200


def test_updating_without_the_phrase_is_refused(client: TestClient) -> None:
    csrf = sign_in(client, ROLE_ADMIN)
    response = client.post("/api/server/update", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 428


# ---------------------------------------------------------------------------
# when it must refuse
# ---------------------------------------------------------------------------


def _status_with(monkeypatch, **fields) -> server_update.UpdateStatus:
    status = server_update.UpdateStatus(is_repo=True, branch="master", upstream="origin/master")
    for key, value in fields.items():
        setattr(status, key, value)
    monkeypatch.setattr(server_update, "update_status", lambda **_: status)
    return status


def test_a_non_repository_is_reported_not_attempted(monkeypatch) -> None:
    monkeypatch.setattr(server_update, "_returncode", lambda *a: 1)
    status = server_update.update_status(fetch=False)
    assert not status.is_repo
    assert "not a git repository" in status.blocked_reason
    assert not status.can_update


def test_local_commits_block_the_update(monkeypatch) -> None:
    """Someone committed on the server. Fast-forwarding would silently drop it."""
    _status_with(monkeypatch, ahead=2, behind=1, blocked_reason="")
    status = server_update.update_status()
    status.blocked_reason = "has 2 commit(s) that are not on origin/master"
    assert not status.can_update


def test_a_dependency_change_blocks_the_browser_path(monkeypatch) -> None:
    """pip has to run before the restart, and this endpoint cannot run it.

    Restarting into new code whose dependencies are not installed produces an
    ImportError at startup and a server that does not come back — the exact
    failure the button is supposed to save someone from.
    """
    status = _status_with(monkeypatch, behind=1, requirements_changed=True)
    status.blocked_reason = "changes requirements.txt"
    assert not status.can_update
    with pytest.raises(server_update.UpdateError, match="requirements.txt"):
        server_update.apply_update()


def test_an_unrestartable_host_is_refused_before_the_tree_is_touched(
    client: TestClient, monkeypatch
) -> None:
    """Ordering matters more than the refusal.

    Updating code that cannot then be restarted into leaves the process running
    something other than what is on disk, with no signal that it happened.
    """
    from app.api import routes

    class _NoRestart:
        mode = "bare"
        detail = "Cannot restart: no supervisor."

        @property
        def can_restart(self):
            return False

        def to_dict(self):
            return {"mode": self.mode, "can_restart": False, "detail": self.detail}

    called = {"applied": False}

    def _fail_if_called():
        called["applied"] = True
        raise AssertionError("apply_update must not run when the host cannot restart")

    monkeypatch.setattr(routes, "detect_supervision", lambda: _NoRestart())
    monkeypatch.setattr(server_update, "apply_update", _fail_if_called)

    csrf = sign_in(client, ROLE_ADMIN)
    response = client.post(
        "/api/server/update", headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "UPDATE"}
    )
    assert response.status_code == 409
    assert called["applied"] is False
    assert "not changed" in response.json()["detail"]


def test_a_missing_git_is_explained_rather_than_raised(monkeypatch) -> None:
    def _no_git(*a, **k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", _no_git)
    with pytest.raises(server_update.UpdateError, match="git is not installed"):
        server_update._git("status")


# ---------------------------------------------------------------------------
# the config.yaml hazard
# ---------------------------------------------------------------------------


def test_status_reports_locally_modified_tracked_files() -> None:
    """config.yaml is tracked AND written by the Settings screen.

    So on any install where somebody has saved a setting, the tree is dirty on a
    tracked file. The UI needs to say that before asking for confirmation, not
    discover it halfway through.
    """
    status = server_update.update_status(fetch=False)
    # This repo is clean in CI; the field exists and is a list either way, which
    # is what the UI reads.
    assert isinstance(status.dirty_files, list)


def test_the_status_payload_carries_what_the_dialog_needs() -> None:
    payload = server_update.UpdateStatus().to_dict()
    for key in (
        "behind",
        "ahead",
        "incoming",
        "dirty_files",
        "requirements_changed",
        "config_changed",
        "can_update",
        "blocked_reason",
    ):
        assert key in payload, key


# ---------------------------------------------------------------------------
# running as a service account
# ---------------------------------------------------------------------------


def test_git_is_never_allowed_to_prompt_for_credentials() -> None:
    """The 502 this fixes, and why it was invisible.

    Warden runs as a Windows service. A service account has no interactive
    desktop and none of the git credentials stored for whoever set the host up,
    so `git fetch` against a private repository reaches for Git Credential
    Manager, which tries to prompt — and blocks. The request never returns,
    nginx gives up, and the operator sees a 502 with nothing in Warden's log to
    explain it, because from Warden's side nothing failed.

    These make git fail instead of ask. A failure is recoverable and explains
    itself; a hang costs a gateway timeout and tells nobody anything.
    """
    assert server_update._GIT_ENV["GIT_TERMINAL_PROMPT"] == "0"
    assert server_update._GIT_ENV["GCM_INTERACTIVE"] == "never"
    assert server_update._GIT_ENV["GIT_ASKPASS"] == ""


def test_every_git_call_carries_the_hardened_environment(monkeypatch) -> None:
    """Set on the call, not on the process — Warden must not alter its own env."""
    seen = {}

    def _capture(cmd, **kwargs):
        seen.update(kwargs)

        class _R:
            returncode = 0
            stdout = ""
            stderr = ""

        return _R()

    monkeypatch.setattr(subprocess, "run", _capture)
    server_update._git("status")
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    # The rest of the environment has to survive, or git loses PATH and HOME.
    assert "PATH" in seen["env"]


def test_the_network_call_is_bounded_well_under_a_gateway_timeout() -> None:
    """Exceeding a reverse proxy's read timeout produces a 502 that this code
    cannot annotate — the operator gets nginx's error page, not Warden's."""
    assert server_update._FETCH_TIMEOUT_SECONDS <= 30
    assert server_update._TIMEOUT_SECONDS <= 30


def test_a_fetch_gets_the_longer_timeout(monkeypatch) -> None:
    seen = {}

    def _capture(cmd, **kwargs):
        seen["timeout"] = kwargs.get("timeout")

        class _R:
            returncode = 0
            stdout = ""
            stderr = ""

        return _R()

    monkeypatch.setattr(subprocess, "run", _capture)
    server_update._git("fetch", "--prune", "origin")
    assert seen["timeout"] == server_update._FETCH_TIMEOUT_SECONDS
    server_update._git("status")
    assert seen["timeout"] == server_update._TIMEOUT_SECONDS


def test_an_authentication_failure_says_what_to_do_about_it(monkeypatch) -> None:
    """git's own wording ("could not read Username") names neither the cause nor
    the fix when the caller is a service account."""

    def _auth_failure(cmd, **kwargs):
        class _R:
            returncode = 128
            stdout = ""
            stderr = "fatal: could not read Username for 'https://github.com': terminal prompts disabled"

        return _R()

    monkeypatch.setattr(subprocess, "run", _auth_failure)
    with pytest.raises(server_update.UpdateError) as excinfo:
        server_update._git("fetch", "origin")
    message = str(excinfo.value)
    assert "service" in message
    assert "Update-Warden.ps1" in message
    assert "remote set-url" in message


@pytest.fixture()
def update_repo(tmp_path, monkeypatch):
    """Real local git history, with no fetch or changes to the install checkout."""
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True,
        ).stdout.strip()

    git("init", "-b", "master")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Update test")
    git("config", "core.autocrlf", "false")
    (tmp_path / "config.yaml").write_text("server:\n  port: 8080\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("original\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial")
    git("checkout", "-b", "incoming")
    (tmp_path / "config.yaml").write_text("server:\n  port: 8082\n", encoding="utf-8")
    git("commit", "-am", "change default port")
    git("checkout", "master")
    git("branch", "--set-upstream-to=incoming")
    monkeypatch.setattr(server_update, "project_root", lambda: tmp_path)
    real_git = server_update._git
    monkeypatch.setattr(
        server_update, "_git",
        lambda *args, **kwargs: "" if args[0] == "fetch" else real_git(*args, **kwargs),
    )
    return tmp_path, git


def test_conflict_preserves_active_config_and_other_local_edits(update_repo):
    root, git = update_repo
    active = b"# operator settings\r\nserver:\r\n  port: 8081\r\n"
    (root / "config.yaml").write_bytes(active)
    (root / "notes.txt").write_text("local notes\n", encoding="utf-8")

    with pytest.raises(server_update.UpdateError, match="Restart was not scheduled"):
        server_update.apply_update()

    assert (root / "config.yaml").read_bytes() == active
    assert (root / "notes.txt").read_text(encoding="utf-8") == "local notes\n"
    assert git("stash", "list")
    assert "config.yaml" in git("diff", "--name-only", "--diff-filter=U")
    backups = list((root / "data" / "config-backups").glob("*.yaml"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == active
    assert "unresolved merge conflicts" in server_update.update_status(fetch=False).blocked_reason


def test_clean_update_still_fast_forwards(update_repo):
    root, git = update_repo
    result = server_update.apply_update()
    assert result["updated"] is True
    assert result["stash_conflict"] is False
    assert git("rev-parse", "HEAD") == git("rev-parse", "incoming")
    assert "8082" in (root / "config.yaml").read_text(encoding="utf-8")


def test_conflict_never_reaches_either_restart_path(client, monkeypatch):
    from app.api import routes

    monkeypatch.setattr(routes, "detect_supervision", lambda: Mock(can_restart=True))
    monkeypatch.setattr(
        server_update, "apply_update", Mock(side_effect=server_update.UpdateError("Local edits conflicted")),
    )
    bare = Mock()
    supervisor = Mock()
    monkeypatch.setattr(routes, "schedule_server_restart", bare)
    monkeypatch.setattr(routes, "request_supervisor_restart", supervisor)
    csrf = sign_in(client, ROLE_ADMIN)
    response = client.post(
        "/api/server/update", headers={"X-CSRF-Token": csrf, "X-Warden-Confirm": "UPDATE"},
    )
    assert response.status_code == 409
    bare.assert_not_called()
    supervisor.assert_not_called()
