from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class StudentPilotConfig:
    enabled: bool = False
    domain: str = "students.mvsu.edu"
    number_start: int = 1
    sam_matches_upn_local: bool = True
    allowlist_ids: list[str] = field(default_factory=list)
    allowlist_only: bool = True
    #: Addresses promised in sent migration notices: local part -> campus ID.
    #: Filled by the import service from PilotReservationStore, not config.
    reserved_locals: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> StudentPilotConfig:
        raw = config.get("student_identity_pilot") or {}
        allowlist = [str(item).strip() for item in (raw.get("allowlist_ids") or []) if str(item).strip()]
        return cls(
            enabled=bool(raw.get("enabled", False)),
            domain=str(raw.get("domain") or "students.mvsu.edu").strip().lower().lstrip("@"),
            number_start=int(raw.get("number_start", 1) or 1),
            sam_matches_upn_local=bool(raw.get("sam_matches_upn_local", True)),
            allowlist_ids=allowlist,
            allowlist_only=bool(raw.get("allowlist_only", True)),
        )

    def normalized_allowlist(self) -> set[str]:
        return {item.strip().upper() for item in self.allowlist_ids if item.strip()}

    def is_allowlisted(self, student_id: str) -> bool:
        if not self.allowlist_ids:
            return True
        return student_id.strip().upper() in self.normalized_allowlist()

    def should_use_pilot_for_id(self, student_id: str, *, pilot_enabled: bool) -> bool:
        if not pilot_enabled:
            return False
        if not self.allowlist_ids:
            return True
        if self.is_allowlisted(student_id):
            return True
        return not self.allowlist_only
