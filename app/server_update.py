"""Pull the latest code, so a restart lands on it.

This is the only place in Warden that changes what the rest of Warden *is*, so
it is deliberately narrow and refuses far more often than it acts. Everything
here answers one of two questions: is this working tree in a state where a
fast-forward is safe, and what exactly would change.

The hazard that shapes the whole module: ``config.yaml`` is tracked in git, and
until Settings saves moved to the untracked ``config.local.yaml`` it was written
by the Settings screen too. An install that saved a setting before then, or
whose file was edited by hand, has a dirty tracked file and a plain pull refuses. Stashing and
reapplying handles the common case; a conflict means the update and the operator
changed the same file, which is a real conflict and not something to guess at —
so it is reported rather than resolved.

What is never touched: ``.env`` and ``data/`` are untracked, so they are outside
everything below. The OIDC secret, job history, snapshots and per-operator
preferences all survive an update.

Deploying from the browser is a convenience, not the supported path. The
PowerShell script at ``deploy/windows/Update-Warden.ps1`` does the same work with
better failure output, can install prerequisites, and — the part that matters —
still works when this endpoint is exactly what is broken.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from app.config import project_root
from app.file_store import atomic_replace

#: Local git operations are all sub-second; anything slower is stuck.
_TIMEOUT_SECONDS = 15

#: The one operation that touches the network. Kept well under a reverse proxy's
#: read timeout, because the visible failure of exceeding it is a 502 from nginx
#: rather than anything this code can explain.
_FETCH_TIMEOUT_SECONDS = 25

#: Environment for every git call, and the reason the browser button works at all.
#:
#: Warden runs as a Windows service. A service account has no interactive desktop
#: and none of the git credentials that were stored for whoever set the host up —
#: so `git fetch` against a private repository reaches for Git Credential
#: Manager, which tries to prompt, and blocks. Nothing times out fast enough for
#: that to look like anything but a hung request, which is exactly how it
#: presented: a 502 from nginx, with no error in Warden's own log.
#:
#: These three make git *fail* instead of *ask*. A failure is recoverable and
#: explains itself; a hang costs a gateway timeout and tells nobody anything.
_GIT_ENV = {
    # Never prompt on the terminal.
    "GIT_TERMINAL_PROMPT": "0",
    # Never open a GUI credential dialog (Git Credential Manager).
    "GCM_INTERACTIVE": "never",
    # Some helpers consult these before the two above; point them at nothing.
    "GIT_ASKPASS": "",
    "SSH_ASKPASS": "",
}

#: Ceiling on how much log we hand back to the browser.
_MAX_COMMITS = 25


class UpdateError(RuntimeError):
    """The update cannot proceed. The message is written to be shown verbatim."""


@dataclass
class UpdateStatus:
    """What an update would do, without doing any of it."""

    is_repo: bool = False
    branch: str = ""
    upstream: str = ""
    current_sha: str = ""
    target_sha: str = ""
    behind: int = 0
    ahead: int = 0
    dirty_files: list[str] = field(default_factory=list)
    incoming: list[str] = field(default_factory=list)
    requirements_changed: bool = False
    config_changed: bool = False
    blocked_reason: str = ""

    @property
    def can_update(self) -> bool:
        return self.is_repo and not self.blocked_reason and self.behind > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_repo": self.is_repo,
            "branch": self.branch,
            "upstream": self.upstream,
            "current_sha": self.current_sha,
            "target_sha": self.target_sha,
            "behind": self.behind,
            "ahead": self.ahead,
            "dirty_files": self.dirty_files,
            "incoming": self.incoming,
            "requirements_changed": self.requirements_changed,
            "config_changed": self.config_changed,
            "can_update": self.can_update,
            "blocked_reason": self.blocked_reason,
        }


def _git_environment() -> dict[str, str]:
    env = dict(os.environ)
    env.update(_GIT_ENV)
    return env


def _git(*args: str, check: bool = True) -> str:
    """Run git in the app root and return stdout.

    `check=False` for the several places where a non-zero exit is a legitimate
    answer ("no upstream", "unrelated histories") rather than a failure.
    """
    timeout = _FETCH_TIMEOUT_SECONDS if args and args[0] == "fetch" else _TIMEOUT_SECONDS
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(project_root()),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_git_environment(),
        )
    except FileNotFoundError as exc:
        raise UpdateError(
            "git is not installed on this host, so Warden cannot update itself. "
            "Install Git for Windows, or use deploy/windows/Update-Warden.ps1 "
            "which installs it."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError(
            f"git {' '.join(args)} did not finish within {timeout}s. Either the "
            "remote is unreachable from this host, or git is waiting for "
            "credentials it cannot ask for. Use "
            "deploy/windows/Update-Warden.ps1 on the server, which runs as you "
            "rather than as the service account."
        ) from exc
    if check and result.returncode != 0:
        combined = f"{result.stderr}\n{result.stdout}".lower()
        if any(
            marker in combined
            for marker in ("authentication failed", "could not read username", "terminal prompts disabled", "403")
        ):
            raise UpdateError(
                "git could not authenticate to the remote. Warden runs as a "
                "Windows service, and a service account does not share the "
                "credentials stored for the person who set the host up. Either "
                "update from the server with deploy/windows/Update-Warden.ps1, "
                "or give the remote a token the service can use:\n"
                "    git remote set-url origin "
                "https://<TOKEN>@github.com/perrylabdevel/warden.git"
            )
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise UpdateError(f"git {' '.join(args)} failed: {detail[-1] if detail else 'unknown error'}")
    return result.stdout.strip()


def _returncode(*args: str) -> int:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(project_root()),
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_git_environment(),
        ).returncode
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return 1


def update_status(*, fetch: bool = True) -> UpdateStatus:
    """Inspect the working tree. Changes nothing except the remote-tracking refs.

    ``fetch`` is the one side effect, and it is the safe kind — it moves
    ``origin/*`` and never the working tree. It is skippable so the UI can poll
    cheaply without hammering the remote.
    """
    status = UpdateStatus()

    if _returncode("rev-parse", "--git-dir") != 0:
        status.blocked_reason = (
            "This install is not a git repository, so there is nothing to pull. "
            "It was deployed by copying files rather than cloning."
        )
        return status
    status.is_repo = True

    if _git("diff", "--name-only", "--diff-filter=U"):
        status.blocked_reason = (
            "This checkout has unresolved merge conflicts. Resolve them on the "
            "server before updating or restarting Warden."
        )
        return status

    status.branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    if status.branch == "HEAD":
        status.blocked_reason = (
            "This install is on a detached HEAD rather than a branch, so there is "
            "no upstream to pull from. Check out a branch first."
        )
        return status

    if fetch:
        try:
            _git("fetch", "--prune", "origin")
        except UpdateError as exc:
            status.blocked_reason = str(exc)
            return status

    upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", check=False)
    if not upstream:
        status.blocked_reason = (
            f"Branch '{status.branch}' has no upstream, so Warden cannot tell what "
            "to update to. Set one with: git branch --set-upstream-to=origin/"
            f"{status.branch}"
        )
        return status
    status.upstream = upstream

    status.current_sha = _git("rev-parse", "--short", "HEAD")

    # Unrelated histories: this repo's history was rebuilt from a fresh root, so
    # a clone predating that has no merge base and cannot fast-forward. Saying so
    # beats letting `git merge --ff-only` fail with something less specific.
    if _returncode("merge-base", "HEAD", upstream) != 0:
        status.blocked_reason = (
            f"This clone shares no history with {upstream}, so it cannot be "
            "fast-forwarded. Repoint it on the server with: "
            f"git checkout -B {status.branch} {upstream}"
        )
        return status

    status.target_sha = _git("rev-parse", "--short", upstream)
    counts = _git("rev-list", "--left-right", "--count", f"HEAD...{upstream}")
    ahead_behind = counts.split()
    if len(ahead_behind) == 2:
        status.ahead = int(ahead_behind[0])
        status.behind = int(ahead_behind[1])

    if status.ahead:
        status.blocked_reason = (
            f"This install has {status.ahead} commit(s) that are not on {upstream}, "
            "so it cannot be fast-forwarded. Someone committed on the server; "
            "resolve it there before updating from the browser."
        )
        return status

    if status.behind:
        log = _git("log", "--oneline", "--no-decorate", f"HEAD..{upstream}")
        status.incoming = log.splitlines()[:_MAX_COMMITS]
        changed = _git("diff", "--name-only", "HEAD", upstream).splitlines()
        status.requirements_changed = "requirements.txt" in changed
        status.config_changed = "config.yaml" in changed

    status.dirty_files = [
        line[3:] for line in _git("status", "--porcelain", "--untracked-files=no").splitlines() if line
    ]

    # A dependency change needs pip, which needs the virtualenv this process is
    # not necessarily allowed to write to, and a restart alone will not install
    # anything. Refuse rather than restart into an ImportError.
    if status.requirements_changed:
        status.blocked_reason = (
            "This update changes requirements.txt, so it needs dependencies "
            "installed before the restart. Run deploy/windows/Update-Warden.ps1 "
            "on the server instead — it handles that."
        )

    return status


def apply_update() -> dict[str, Any]:
    """Fast-forward the working tree. Does **not** restart — the caller does that.

    Kept separate from the restart on purpose: an update that lands badly should
    be visible before the process that could report it is replaced.
    """
    status = update_status(fetch=True)
    if not status.is_repo or status.blocked_reason:
        raise UpdateError(status.blocked_reason or "This install cannot be updated.")
    if status.behind == 0:
        return {"updated": False, "detail": "Already up to date.", **status.to_dict()}

    config_path = project_root() / "config.yaml"
    try:
        config_bytes = config_path.read_bytes()
        backup_dir = project_root() / "data" / "config-backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"config-{uuid4().hex}.yaml"
        backup_path.write_bytes(config_bytes)
    except OSError as exc:
        raise UpdateError("Could not back up config.yaml; the update was not started.") from exc

    def restore_config() -> None:
        try:
            temporary = config_path.with_name(f".config-restore-{uuid4().hex}.tmp")
            temporary.write_bytes(config_bytes)
            atomic_replace(temporary, config_path)
        except OSError as exc:
            raise UpdateError(
                f"Could not restore config.yaml. Restart was not scheduled. "
                f"Restore the backup at {backup_path} before restarting."
            ) from exc

    stashed = False
    if status.dirty_files:
        # `--quiet` still returns non-zero on failure, which _git turns into an
        # UpdateError before anything has moved.
        _git("stash", "push", "--message", "warden-self-update")
        stashed = True

    try:
        _git("merge", "--ff-only", status.upstream)
    except UpdateError:
        if stashed:
            restored = _returncode("stash", "pop") == 0
            restore_config()
            if not restored:
                raise UpdateError(
                    "The update failed and local edits could not be reapplied. "
                    "The active config.yaml was restored; the recovery stash was "
                    "retained. Resolve the checkout on the server before restarting. "
                    f"Configuration backup: {backup_path}"
                ) from None
        raise

    if stashed:
        # A conflicting pop keeps the stash. Leave every other local edit and
        # the conflict index intact for recovery; never reset the whole tree.
        if _returncode("stash", "pop") != 0:
            restore_config()
            raise UpdateError(
                "Code updated, but local edits conflicted. The active config.yaml "
                "was restored and the recovery stash was retained. Restart was "
                "not scheduled. Resolve the checkout on the server before "
                f"restarting. Configuration backup: {backup_path}"
            )

    after = update_status(fetch=False)
    return {
        "updated": True,
        "previous_sha": status.current_sha,
        "current_sha": after.current_sha,
        "applied": len(status.incoming),
        "incoming": status.incoming,
        "stash_conflict": False,
        "detail": f"Updated {status.current_sha} to {after.current_sha}.",
    }
