"""One dated view of both directories, held in memory and on disk.

Warden used to keep three independent TTL caches — the AD sweep, an Entra
sign-in map, and a cloud user list — each expiring on its own timer. Screens
reading two of them could describe two different moments without saying so, and
nothing let an operator decide when the cost of a re-fetch landed.

A snapshot replaces that with an explicit contract: one fetch of both
directories, one timestamp, held until someone asks for a new one. Screens read
it and show its age. Writes do not trust it — see the module note below.

**Snapshots are for reading, never for writing.** A two-hour-old snapshot saying
an account is disabled is not evidence it is still disabled. Anything that
modifies AD re-reads its targets live at the moment it acts; the snapshot only
decides what an operator is shown and asked about.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.ad.client import ADClient, build_ad_config, excluded_ous_from_config
from app.ad.user_record import ADUserRecord, normalize_key, ou_from_dn
from app.azure.graph_client import GraphDirectoryClient, parse_sign_in_activity
from app.config import get_settings, load_yaml_config, project_root

#: Bumped when the on-disk shape changes. A snapshot written by an older Warden
#: is discarded rather than misread — it costs one refresh, not a wrong answer.
SNAPSHOT_FORMAT = 2

DEFAULT_SNAPSHOT_DIR = "data/snapshots"

#: How many dated copies to keep beside latest.json. Enough to answer "what
#: changed since last week" without letting the directory grow unbounded.
HISTORY_LIMIT = 10

_MEMORY_LOCK = threading.Lock()
_MEMORY: dict[str, "DirectorySnapshot"] = {}


def _iso(value: datetime | None) -> str:
    return value.astimezone(timezone.utc).isoformat() if value else ""


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def record_to_dict(user: ADUserRecord) -> dict[str, Any]:
    return {
        "dn": user.dn,
        "ou": user.ou,
        "sam_account_name": user.sam_account_name,
        "user_principal_name": user.user_principal_name,
        "mail": user.mail,
        "extension_attribute1": user.extension_attribute1,
        "extension_attribute3": user.extension_attribute3,
        "extension_attribute9": user.extension_attribute9,
        "given_name": user.given_name,
        "surname": user.surname,
        "display_name": user.display_name,
        "enabled": user.enabled,
        "last_logon": _iso(user.last_logon),
        "when_created": _iso(user.when_created),
    }


def record_from_dict(raw: dict[str, Any]) -> ADUserRecord:
    return ADUserRecord(
        dn=raw.get("dn", ""),
        ou=raw.get("ou", ""),
        sam_account_name=raw.get("sam_account_name", ""),
        user_principal_name=raw.get("user_principal_name", ""),
        mail=raw.get("mail", ""),
        extension_attribute3=raw.get("extension_attribute3", ""),
        extension_attribute9=raw.get("extension_attribute9", ""),
        given_name=raw.get("given_name", ""),
        surname=raw.get("surname", ""),
        display_name=raw.get("display_name", ""),
        enabled=bool(raw.get("enabled", True)),
        last_logon=_parse_iso(raw.get("last_logon", "")),
        when_created=_parse_iso(raw.get("when_created", "")),
        extension_attribute1=raw.get("extension_attribute1", ""),
    )


#: Why an account has no cloud sign-in date. These are three different facts and
#: collapsing them loses the most useful one: an AD account with no cloud object
#: at all was never synced, which in a duplicate cluster is a strong hint it is
#: the dead one. Rendered as "never signed in" it would look identical to a
#: synced account that is merely idle.
SIGN_IN_UNMATCHED = "no_cloud_account"
SIGN_IN_NEVER = "never"
SIGN_IN_SEEN = "seen"


@dataclass
class SignInFact:
    """Last sign-in across both directories, and where the answer came from."""

    state: str
    at: datetime | None = None
    source: str = ""

    @property
    def days(self) -> int | None:
        if self.at is None:
            return None
        delta = datetime.now(timezone.utc) - self.at.astimezone(timezone.utc)
        return max(0, delta.days)


@dataclass
class DirectorySnapshot:
    captured_at: datetime
    search_base: str
    exclude_machine_accounts: bool = True
    ad_users: list[ADUserRecord] = field(default_factory=list)
    cloud_users: list[dict[str, Any]] = field(default_factory=list)
    #: Per source: {"ok": bool, "count": int, "error": str}. A snapshot with a
    #: failed source is still usable — it just has to say so, rather than
    #: presenting AD-only numbers under a heading that implies both.
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._rebuild_indexes()

    def _rebuild_indexes(self) -> None:
        self._cloud_by_dn: dict[str, dict[str, Any]] = {}
        self._cloud_by_identity: dict[str, dict[str, Any]] = {}
        for cloud in self.cloud_users:
            on_prem_dn = normalize_key(str(cloud.get("onPremisesDistinguishedName") or ""))
            if on_prem_dn:
                self._cloud_by_dn[on_prem_dn] = cloud
            for key in (cloud.get("userPrincipalName"), cloud.get("mail")):
                normalized = normalize_key(str(key or ""))
                if normalized:
                    self._cloud_by_identity.setdefault(normalized, cloud)

    @property
    def age_seconds(self) -> int:
        delta = datetime.now(timezone.utc) - self.captured_at.astimezone(timezone.utc)
        return max(0, int(delta.total_seconds()))

    @property
    def has_cloud(self) -> bool:
        return bool(self.sources.get("m365", {}).get("ok"))

    def cloud_for(self, user: ADUserRecord) -> dict[str, Any] | None:
        """Find the Entra object for an AD account.

        onPremisesDistinguishedName is the join Entra itself maintains, so it is
        tried first. UPN and mail are the fallback for accounts Graph reports
        without it — they are weaker, because two AD accounts in a duplicate
        cluster can carry addresses that resolve to one cloud object.
        """
        by_dn = self._cloud_by_dn.get(normalize_key(user.dn))
        if by_dn is not None:
            return by_dn
        for key in (user.user_principal_name, user.mail):
            normalized = normalize_key(key)
            if normalized and normalized in self._cloud_by_identity:
                return self._cloud_by_identity[normalized]
        return None

    def sign_in_for(self, user: ADUserRecord) -> SignInFact:
        """Last sign-in from either directory, whichever is later."""
        cloud = self.cloud_for(user) if self.has_cloud else None
        cloud_at = parse_sign_in_activity(cloud.get("signInActivity")) if cloud else None
        ad_at = user.last_logon

        if cloud_at and (ad_at is None or cloud_at > ad_at):
            return SignInFact(state=SIGN_IN_SEEN, at=cloud_at, source="m365")
        if ad_at:
            return SignInFact(state=SIGN_IN_SEEN, at=ad_at, source="ad")
        if self.has_cloud and cloud is None:
            return SignInFact(state=SIGN_IN_UNMATCHED)
        return SignInFact(state=SIGN_IN_NEVER)

    def sign_in_by_identity(self) -> dict[str, datetime]:
        """Cloud sign-ins keyed by UPN/mail, the shape the audit analyzer wants."""
        lookup: dict[str, datetime] = {}
        for cloud in self.cloud_users:
            sign_in = parse_sign_in_activity(cloud.get("signInActivity"))
            if sign_in is None:
                continue
            for key in (cloud.get("userPrincipalName"), cloud.get("mail")):
                normalized = normalize_key(str(key or ""))
                if not normalized:
                    continue
                existing = lookup.get(normalized)
                if existing is None or sign_in > existing:
                    lookup[normalized] = sign_in
        return lookup

    def drop_accounts(self, distinguished_names: list[str]) -> int:
        """Forget accounts a write just removed, without re-scanning.

        A bulk delete of twenty accounts should not cost a fresh sweep of eight
        thousand. The snapshot is only wrong about those twenty, so it is
        corrected in place and keeps its original timestamp — it is still the
        same observation, minus what is provably gone.
        """
        targets = {normalize_key(dn) for dn in distinguished_names if dn}
        if not targets:
            return 0
        before = len(self.ad_users)
        self.ad_users = [user for user in self.ad_users if normalize_key(user.dn) not in targets]
        self.cloud_users = [
            cloud
            for cloud in self.cloud_users
            if normalize_key(str(cloud.get("onPremisesDistinguishedName") or "")) not in targets
        ]
        self._rebuild_indexes()
        return before - len(self.ad_users)

    def apply_disable(self, old_dn: str, new_dn: str) -> bool:
        """Record that an account was disabled, and moved if its DN changed.

        The retire path disables an account and moves it to the DISABLED OU, so
        a snapshot that keeps showing it enabled in its old OU is wrong in the
        two ways that matter most to duplicate cleanup. Correcting it costs
        nothing next to re-fetching the directory.
        """
        return self._apply_state(old_dn, new_dn, enabled=False)

    def apply_enable(self, old_dn: str, new_dn: str) -> bool:
        """The restore path's mirror image: enabled again, and moved back out."""
        return self._apply_state(old_dn, new_dn, enabled=True)

    def _apply_state(self, old_dn: str, new_dn: str, *, enabled: bool) -> bool:
        target = normalize_key(old_dn)
        for index, user in enumerate(self.ad_users):
            if normalize_key(user.dn) != target:
                continue
            resolved_dn = (new_dn or "").strip() or user.dn
            self.ad_users[index] = replace(
                user,
                dn=resolved_dn,
                ou=ou_from_dn(resolved_dn),
                enabled=enabled,
            )
            self._rebuild_indexes()
            return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": SNAPSHOT_FORMAT,
            "captured_at": _iso(self.captured_at),
            "search_base": self.search_base,
            "exclude_machine_accounts": self.exclude_machine_accounts,
            "sources": self.sources,
            "ad_users": [record_to_dict(user) for user in self.ad_users],
            "cloud_users": self.cloud_users,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DirectorySnapshot | None":
        if int(raw.get("format", 0)) != SNAPSHOT_FORMAT:
            return None
        captured_at = _parse_iso(raw.get("captured_at", ""))
        if captured_at is None:
            return None
        return cls(
            captured_at=captured_at,
            search_base=raw.get("search_base", ""),
            exclude_machine_accounts=bool(raw.get("exclude_machine_accounts", True)),
            ad_users=[record_from_dict(item) for item in raw.get("ad_users", [])],
            cloud_users=list(raw.get("cloud_users", [])),
            sources=dict(raw.get("sources", {})),
        )

    def status(self) -> dict[str, Any]:
        """Everything a screen needs to render the age banner."""
        return {
            "captured_at": _iso(self.captured_at),
            "age_seconds": self.age_seconds,
            "search_base": self.search_base,
            "ad_count": len(self.ad_users),
            "cloud_count": len(self.cloud_users),
            "has_cloud": self.has_cloud,
            "sources": self.sources,
        }


class SnapshotService:
    """Builds, stores and serves the shared snapshot."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")

    # -- storage ----------------------------------------------------------

    def _snapshot_dir(self) -> Path:
        rel = (self.config.get("paths", {}) or {}).get("snapshots", DEFAULT_SNAPSHOT_DIR)
        path = project_root() / rel
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _latest_path(self) -> Path:
        return self._snapshot_dir() / "latest.json"

    def _memory_key(self) -> str:
        return (self.settings.azure_tenant_id or "default").strip().lower()

    def _write(self, snapshot: DirectorySnapshot) -> None:
        payload = json.dumps(snapshot.to_dict())
        latest = self._latest_path()
        # Write beside the target and replace, so a crash mid-write cannot leave
        # a truncated latest.json that every screen then fails to load.
        staging = latest.with_suffix(".tmp")
        staging.write_text(payload, encoding="utf-8")
        staging.replace(latest)

        stamp = snapshot.captured_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        (self._snapshot_dir() / f"snapshot-{stamp}.json").write_text(payload, encoding="utf-8")
        self._prune_history()

    def _prune_history(self) -> None:
        history = sorted(self._snapshot_dir().glob("snapshot-*.json"))
        for path in history[: max(0, len(history) - HISTORY_LIMIT)]:
            path.unlink(missing_ok=True)

    def _read(self) -> DirectorySnapshot | None:
        path = self._latest_path()
        if not path.exists():
            return None
        try:
            return DirectorySnapshot.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            # A corrupt or unreadable snapshot is not worth failing a page load
            # over — the caller refreshes and gets a good one.
            return None

    def current(self) -> DirectorySnapshot | None:
        """The live snapshot: memory first, then disk from a previous run."""
        key = self._memory_key()
        with _MEMORY_LOCK:
            hit = _MEMORY.get(key)
        if hit is not None:
            return hit
        loaded = self._read()
        if loaded is not None:
            with _MEMORY_LOCK:
                _MEMORY[key] = loaded
        return loaded

    def store(self, snapshot: DirectorySnapshot) -> None:
        with _MEMORY_LOCK:
            _MEMORY[self._memory_key()] = snapshot
        self._write(snapshot)

    def mark_disabled(self, moves: list[tuple[str, str]]) -> int:
        """Apply retire results (old DN -> new DN) to the stored snapshot."""
        snapshot = self.current()
        if snapshot is None:
            return 0
        applied = sum(1 for old_dn, new_dn in moves if snapshot.apply_disable(old_dn, new_dn))
        if applied:
            self.store(snapshot)
        return applied

    def mark_enabled(self, moves: list[tuple[str, str]]) -> int:
        """Apply restore results (old DN -> new DN) to the stored snapshot."""
        snapshot = self.current()
        if snapshot is None:
            return 0
        applied = sum(1 for old_dn, new_dn in moves if snapshot.apply_enable(old_dn, new_dn))
        if applied:
            self.store(snapshot)
        return applied

    def forget_accounts(self, distinguished_names: list[str]) -> int:
        """Drop deleted accounts from the stored snapshot, memory and disk."""
        snapshot = self.current()
        if snapshot is None:
            return 0
        removed = snapshot.drop_accounts(distinguished_names)
        if removed:
            self.store(snapshot)
        return removed

    # -- building ---------------------------------------------------------

    def _ad_client(self) -> ADClient:
        if not self.settings.ad_bind_user or not self.settings.ad_bind_password:
            raise ValueError(
                "AD credentials are not configured. Copy .env.example to .env and set "
                "AD_BIND_USER / AD_BIND_PASSWORD."
            )
        return ADClient(
            build_ad_config(self.config),
            self.settings.ad_bind_user,
            self.settings.ad_bind_password,
            deprioritize_ous=excluded_ous_from_config(self.config),
        )

    def _graph_client(self) -> GraphDirectoryClient | None:
        if not all(
            [
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            ]
        ):
            return None
        return GraphDirectoryClient(
            self.settings.azure_tenant_id,
            self.settings.azure_client_id,
            self.settings.azure_client_secret,
        )

    def _fetch_ad(self, search_base: str, exclude_machine_accounts: bool) -> list[ADUserRecord]:
        with self._ad_client() as client:
            return client.scan_users(
                search_base, exclude_machine_accounts=exclude_machine_accounts
            )

    def _fetch_cloud(self) -> list[dict[str, Any]]:
        client = self._graph_client()
        if client is None:
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, AZURE_CLIENT_ID "
                "and AZURE_CLIENT_SECRET in .env."
            )
        # The audit projection already carries signInActivity and
        # onPremisesDistinguishedName, so one sweep answers both "when did they
        # last sign in" and "which AD account is this".
        return client.iter_all_users_for_audit()

    def refresh(self, *, search_base: str | None = None) -> DirectorySnapshot:
        """Fetch both directories and replace the stored snapshot.

        The two fetches run together and are reported separately: Graph being
        unconfigured or failing yields an AD-only snapshot that says so, rather
        than failing the refresh outright. AD failing does fail it — a snapshot
        with no AD in it is not a snapshot of this directory.
        """
        self.reload_config()
        audit_cfg = self.config.get("ad_audit", {}) or {}
        resolved_base = (
            search_base or audit_cfg.get("search_base") or self.config["ad"]["base_dn"]
        ).strip()
        exclude_machine_accounts = bool(audit_cfg.get("exclude_machine_accounts", True))
        include_cloud = bool(audit_cfg.get("include_cloud_sign_in", True))

        sources: dict[str, dict[str, Any]] = {}
        cloud_users: list[dict[str, Any]] = []

        with ThreadPoolExecutor(max_workers=2) as executor:
            ad_future = executor.submit(self._fetch_ad, resolved_base, exclude_machine_accounts)
            cloud_future = executor.submit(self._fetch_cloud) if include_cloud else None

            ad_users = ad_future.result()
            sources["ad"] = {"ok": True, "count": len(ad_users), "error": ""}

            if cloud_future is None:
                sources["m365"] = {
                    "ok": False,
                    "count": 0,
                    "error": "M365 sign-in is disabled (ad_audit.include_cloud_sign_in).",
                }
            else:
                try:
                    cloud_users = cloud_future.result()
                    sources["m365"] = {"ok": True, "count": len(cloud_users), "error": ""}
                except Exception as exc:
                    sources["m365"] = {"ok": False, "count": 0, "error": str(exc)}

        snapshot = DirectorySnapshot(
            captured_at=datetime.now(timezone.utc),
            search_base=resolved_base,
            exclude_machine_accounts=exclude_machine_accounts,
            ad_users=ad_users,
            cloud_users=cloud_users,
            sources=sources,
        )
        self.store(snapshot)
        return snapshot

    def current_or_refresh(self, *, search_base: str | None = None) -> DirectorySnapshot:
        """Read the snapshot, building one on first use."""
        snapshot = self.current()
        if snapshot is not None:
            return snapshot
        return self.refresh(search_base=search_base)


def clear_snapshot_memory() -> None:
    """Drop the in-process copy. Disk is untouched; tests and restarts use this."""
    with _MEMORY_LOCK:
        _MEMORY.clear()
