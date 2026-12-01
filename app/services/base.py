"""What every Warden service shares: config, credentials, and clients.

Ten services each carried their own `reload_config`, six carried a byte-identical
`_ad_client`, and seven built a Graph client in two different shapes. That is not
just repetition — it is ten independent reads of the same `config.yaml`, so two
services answering one request could disagree about what the config said if it
was saved in between, and a fix to the "AD credentials are not configured"
message reached one screen out of six.

Subclasses override `configure()` for whatever they derive from the config.
It runs on construction and on every reload, so derived state can never go stale
behind `self.config`.
"""

from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any, ClassVar

from app.ad.client import ADClient, build_ad_config, excluded_ous_from_config
from app.audit.logger import build_audit_logger
from app.azure.graph_client import GraphDirectoryClient, GraphSignInClient
from app.config import get_settings, load_yaml_config, local_config_path, project_root

AD_CREDENTIALS_MISSING = (
    "AD credentials are not configured. Copy .env.example to .env and set "
    "AD_BIND_USER / AD_BIND_PASSWORD."
)

GRAPH_NOT_CONFIGURED = (
    "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
    "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
)


#: Parsed `config.yaml`, keyed by the file's identity rather than its path, so a
#: saved change is picked up on the next read and an unchanged file is not
#: re-parsed. Never handed out directly — see `_load_config`.
_CONFIG_CACHE: dict[Path, tuple[tuple[int, int], dict[str, Any]]] = {}
_CONFIG_LOCK = threading.Lock()


def _load_config(path: Path) -> dict[str, Any]:
    """`config.yaml`, re-parsed only when it has actually changed on disk.

    Every read path in the app calls `reload_config`, and parsing this file
    costs ~43 ms. Quick search calls it twice per keystroke, which made a 3 ms
    lookup an 89 ms one — the reload, not the search, was the whole cost. The
    stat is the fix: it keeps the "always current" contract this class exists to
    provide while paying for it only when someone has saved something.

    Callers get a copy, because they are handed a mutable dict and the cached
    one has to stay pristine.
    """
    try:
        info = path.stat()
        stamp: tuple = (info.st_mtime_ns, info.st_size)
        # The host override is part of the config too: an edit to it alone
        # must be picked up as promptly as one to config.yaml.
        local = local_config_path(path)
        if local.exists():
            local_info = local.stat()
            stamp += (local_info.st_mtime_ns, local_info.st_size)
    except OSError:
        return load_yaml_config(path)

    with _CONFIG_LOCK:
        cached = _CONFIG_CACHE.get(path)
        if cached is not None and cached[0] == stamp:
            return copy.deepcopy(cached[1])

    parsed = load_yaml_config(path)
    with _CONFIG_LOCK:
        _CONFIG_CACHE[path] = (stamp, parsed)
    return copy.deepcopy(parsed)


def clear_config_cache() -> None:
    """Forget the parsed config. For tests that rewrite the file in place."""
    with _CONFIG_LOCK:
        _CONFIG_CACHE.clear()


class ConfigBackedService:
    """A service that reads `config.yaml` and talks to AD and/or Graph."""

    #: Services that record jobs get an audit logger. The two read-only ones —
    #: the directory grid and the snapshot — have nothing to record.
    keeps_audit_log: ClassVar[bool] = True

    config: dict[str, Any]

    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = _load_config(project_root() / "config.yaml")
        if self.keeps_audit_log:
            self.audit = build_audit_logger(self.config, project_root())
        self.configure()

    def configure(self) -> None:
        """Derive service-specific state from `self.config`.

        Called on construction and after every reload. Override instead of
        overriding `reload_config`, so the base contract stays in one place.
        """

    # ------------------------------------------------------------------ AD

    def _ad_client(self) -> ADClient:
        if not self.settings.ad_bind_user or not self.settings.ad_bind_password:
            raise ValueError(AD_CREDENTIALS_MISSING)
        return ADClient(
            build_ad_config(self.config),
            self.settings.ad_bind_user,
            self.settings.ad_bind_password,
            deprioritize_ous=excluded_ous_from_config(self.config),
        )

    # ----------------------------------------------------------- sync host

    def _sync_host_credentials(self) -> tuple[str, str]:
        """Who Warden connects to the AD Connect host as.

        `AD_SYNC_USER` when set, the LDAP bind account otherwise. They are
        separable because they need different things: the bind account needs
        directory rights, and the sync-host account needs to be a **local
        administrator on that one server** so its WinRM session carries an
        elevated token. Without one, the ADSyncManagement named pipe refuses the
        call, and run history, connector-space lookups and every engine repair
        fail with "no endpoint listening" while the sync-database cmdlets answer
        normally — a failure that reads as a permissions problem and is not one.

        Both halves are required to override; a user without a password falls
        back rather than half-applying, because a half-set credential fails at
        the far end with an error that names neither.
        """
        user = (self.settings.ad_sync_user or "").strip()
        password = self.settings.ad_sync_password or ""
        if user and password:
            return user, password
        return self.settings.ad_bind_user, self.settings.ad_bind_password

    def _sync_host_account(self) -> str:
        """Which account the sync host is contacted as. Never the password."""
        user, _ = self._sync_host_credentials()
        return user

    def _sync_host_auth(self) -> dict[str, str]:
        """The credential as the keyword pair every `app.ad.sync` entry point takes.

        A helper rather than two positional reads at each call site: there are
        eight of them across four services, and a site that passed the bind user
        with the sync password would fail at the far end with an error naming
        neither.
        """
        user, password = self._sync_host_credentials()
        return {"bind_user": user, "bind_password": password}

    # --------------------------------------------------------------- Graph

    def _graph_configured(self) -> bool:
        return all(
            [
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            ]
        )

    def _graph_client(self, *, required: bool = True) -> GraphDirectoryClient | None:
        """Graph directory client, or None when Graph is optional here.

        The two behaviours used to be separate copies with the same name and
        different return types, so a caller could not tell which one it had.
        `required` states it: a cloud-only operation cannot proceed without
        Graph and says so, while a screen that merely enriches on-prem data with
        cloud detail carries on without it.
        """
        if not self._graph_configured():
            if required:
                raise ValueError(GRAPH_NOT_CONFIGURED)
            return None
        try:
            return GraphDirectoryClient(
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            )
        except ValueError:
            if required:
                raise
            return None

    def _graph_sign_in_client(self) -> GraphSignInClient | None:
        """Sign-in activity client. Always optional — it only adds detail."""
        if not self._graph_configured():
            return None
        try:
            return GraphSignInClient(
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            )
        except ValueError:
            return None
