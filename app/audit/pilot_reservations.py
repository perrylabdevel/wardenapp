"""Addresses promised to students ahead of the @students.mvsu.edu switch.

A migration notice tells a student "your address will become jsmith1@…" a week
before anything changes. Nothing in AD holds that address yet, so without a
record of the promise the next allocation — another John Smith created by an
import, or the migration itself run after someone else took `jsmith1` — would
hand out a different address than the one in the student's inbox.

This file is that record. One entry per notified account, written only by a
live notice that was actually sent, read by every pilot allocation (migration,
notice, import), and released when the account is migrated. It lives beside
the job files under `data/audit/`, so like them it exists only on the host that
sent the notices.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

RESERVATIONS_FILENAME = "pilot-identity-reservations.json"

_LOCK = threading.Lock()


def _key(dn: str) -> str:
    return str(dn or "").strip().casefold()


def _student_key(student_id: str) -> str:
    return str(student_id or "").strip().upper()


class PilotReservationStore:
    def __init__(self, audit_dir: Path) -> None:
        self.path = Path(audit_dir) / RESERVATIONS_FILENAME

    def load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            # An unreadable file must not be read as "nothing promised": that is
            # how two students end up told the same address. Fail loudly.
            raise ValueError(f"Cannot read pilot address reservations at {self.path}")
        entries = data.get("reservations") if isinstance(data, dict) else None
        return dict(entries) if isinstance(entries, dict) else {}

    def _write(self, entries: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"reservations": entries}, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def for_account(
        self,
        dn: str,
        student_id: str = "",
        entries: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """This account's reservation, matched on DN and then on campus ID.

        The campus ID fallback covers an account whose DN changed between the
        notice and the migration (moved OU, renamed CN).
        """
        entries = self.load() if entries is None else entries
        hit = entries.get(_key(dn))
        if hit:
            return hit
        wanted = _student_key(student_id)
        if not wanted:
            return None
        for entry in entries.values():
            if _student_key(entry.get("student_id", "")) == wanted:
                return entry
        return None

    def locals_held_by_others(
        self,
        dn: str,
        student_id: str = "",
        entries: dict[str, dict[str, Any]] | None = None,
    ) -> set[str]:
        entries = self.load() if entries is None else entries
        own = self.for_account(dn, student_id, entries)
        own_local = str((own or {}).get("local") or "").casefold()
        return {
            str(entry.get("local") or "").casefold()
            for entry in entries.values()
            if entry.get("local") and str(entry.get("local")).casefold() != own_local
        }

    def held_locals(self) -> dict[str, str]:
        """local part -> campus ID it is promised to (upper-cased)."""
        return {
            str(entry.get("local") or "").casefold(): _student_key(entry.get("student_id", ""))
            for entry in self.load().values()
            if entry.get("local")
        }

    def reserve(self, entry: dict[str, Any]) -> None:
        dn = _key(entry.get("distinguished_name", ""))
        if not dn or not entry.get("local"):
            raise ValueError("A reservation needs a distinguished name and a local part")
        with _LOCK:
            entries = self.load()
            # One promise per person: a re-notice replaces the old entry rather
            # than leaving a second address held for them.
            wanted = _student_key(entry.get("student_id", ""))
            if wanted:
                for key in [k for k, v in entries.items() if _student_key(v.get("student_id", "")) == wanted]:
                    entries.pop(key, None)
            entries[dn] = dict(entry)
            self._write(entries)

    def release(self, dn: str, student_id: str = "") -> bool:
        with _LOCK:
            entries = self.load()
            removed = entries.pop(_key(dn), None) is not None
            wanted = _student_key(student_id)
            if wanted:
                for key in [k for k, v in entries.items() if _student_key(v.get("student_id", "")) == wanted]:
                    entries.pop(key, None)
                    removed = True
            if removed:
                self._write(entries)
            return removed


__all__ = ["PilotReservationStore", "RESERVATIONS_FILENAME"]
