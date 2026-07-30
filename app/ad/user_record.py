from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class ADUserRecord:
    dn: str
    ou: str
    sam_account_name: str
    user_principal_name: str
    mail: str
    extension_attribute3: str
    extension_attribute9: str
    given_name: str
    surname: str
    display_name: str
    enabled: bool
    last_logon: datetime | None
    when_created: datetime | None
    # Optional Tier-0 signal for the non-person classifier (issue #3);
    # defaulted so existing call sites and cached scans stay compatible.
    extension_attribute1: str = ""

    @property
    def days_since_logon(self) -> int | None:
        if self.last_logon is None:
            return None
        delta = datetime.now(timezone.utc) - self.last_logon.astimezone(timezone.utc)
        return max(0, delta.days)

    @property
    def days_since_created(self) -> int | None:
        if self.when_created is None:
            return None
        delta = datetime.now(timezone.utc) - self.when_created.astimezone(timezone.utc)
        return max(0, delta.days)


def effective_last_sign_in(
    user: ADUserRecord,
    cloud_sign_in: datetime | None = None,
) -> datetime | None:
    candidates: list[datetime] = []
    if user.last_logon is not None:
        candidates.append(user.last_logon.astimezone(timezone.utc))
    if cloud_sign_in is not None:
        candidates.append(cloud_sign_in.astimezone(timezone.utc))
    return max(candidates) if candidates else None


def lookup_cloud_sign_in(user: ADUserRecord, cloud_sign_in_by_identity: dict[str, datetime]) -> datetime | None:
    for key in (user.user_principal_name, user.mail):
        normalized = normalize_key(key)
        if normalized and normalized in cloud_sign_in_by_identity:
            return cloud_sign_in_by_identity[normalized]
    return None


def days_since(value: datetime | None) -> int | None:
    if value is None:
        return None
    delta = datetime.now(timezone.utc) - value.astimezone(timezone.utc)
    return max(0, delta.days)


def stale_reason(
    user: ADUserRecord,
    *,
    stale_days: int,
    cloud_sign_in: datetime | None = None,
) -> str | None:
    """Return stale detail message, or None if the account is not stale."""
    effective = effective_last_sign_in(user, cloud_sign_in)
    if effective is not None:
        effective_days = days_since(effective)
        if effective_days is not None and effective_days < stale_days:
            return None

        parts: list[str] = []
        if user.last_logon is not None:
            parts.append(f"AD last logon {user.days_since_logon} days ago")
        elif user.days_since_created is not None:
            parts.append(f"no AD logon; account created {user.days_since_created} days ago")
        else:
            parts.append("no AD logon on record")

        cloud_days = days_since(cloud_sign_in)
        if cloud_days is not None:
            parts.append(f"M365 last sign-in {cloud_days} days ago")
        elif cloud_sign_in is None and user.last_logon is None:
            parts.append("no M365 sign-in on record")

        return f"{'; '.join(parts)} (threshold {stale_days} days)"

    age = user.days_since_created
    if age is not None and age < stale_days:
        return None
    if age is not None:
        return (
            f"No AD or M365 sign-in; account created {age} days ago "
            f"(threshold {stale_days} days)"
        )
    return f"No AD or M365 sign-in and created date unknown (threshold {stale_days} days)"


def ou_from_dn(dn: str) -> str:
    parts: list[str] = []
    for piece in dn.split(","):
        piece = piece.strip()
        if piece.upper().startswith("OU="):
            parts.append(piece[3:])
    return " / ".join(reversed(parts))


def parse_last_logon(value: object) -> datetime | None:
    if value is None or value == "" or value == 0:
        return None
    if isinstance(value, datetime):
        if value.year <= 1601:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, (int, float)):
        ticks = int(value)
        if ticks <= 0:
            return None
        from datetime import timedelta

        epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
        return epoch + timedelta(microseconds=ticks / 10)
    return None


def parse_when_created(value: object) -> datetime | None:
    return parse_last_logon(value)


def format_pwd_last_set(value: object) -> str:
    """Return ISO timestamp or a fixed label when password must change at logon."""
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)) and int(value) == 0:
        return "Must change at next logon"
    if isinstance(value, datetime) and value.year <= 1601:
        return "Must change at next logon"
    parsed = parse_last_logon(value)
    return parsed.isoformat() if parsed else ""


#: ADS_UF_ACCOUNTDISABLE — the one bit of userAccountControl that says "disabled".
#: The rest of the integer carries unrelated decisions (password never expires,
#: smartcard required), so code that flips this flag must mask rather than replace.
ACCOUNT_DISABLED_FLAG = 2


def is_account_enabled(user_account_control: object) -> bool:
    try:
        uac = int(user_account_control)
    except (TypeError, ValueError):
        return True
    return not bool(uac & ACCOUNT_DISABLED_FLAG)


def normalize_key(value: str) -> str:
    return (value or "").strip().lower()


def is_under_ou(dn: str, ou_dn: str) -> bool:
    dn_norm = (dn or "").strip().lower()
    ou_norm = (ou_dn or "").strip().lower()
    if not dn_norm or not ou_norm:
        return False
    return dn_norm.endswith(ou_norm) or dn_norm.endswith(f",{ou_norm}")


def parse_cn_from_dn(dn: str) -> str:
    relative = (dn or "").split(",", 1)[0].strip()
    if relative.upper().startswith("CN="):
        return relative[3:]
    return relative


def build_unique_cn_candidates(
    *,
    display_name: str,
    sam_account_name: str,
    extension_attribute3: str,
    current_cn: str = "",
) -> list[str]:
    """CN values to try when moving into an OU that already has the same name."""
    base = (display_name or current_cn or sam_account_name).strip()
    sam = sam_account_name.strip()
    ext3 = extension_attribute3.strip()

    candidates: list[str] = []
    if base and sam:
        candidates.append(f"{base} ({sam})")
    if base and ext3 and ext3 != sam:
        candidates.append(f"{base} ({ext3})")
    if sam:
        candidates.append(sam)
        for suffix in range(2, 11):
            candidates.append(f"{sam}{suffix}")

    seen: set[str] = set()
    ordered: list[str] = []
    current_key = current_cn.strip().casefold()
    for candidate in candidates:
        key = candidate.casefold()
        if not candidate or key == current_key or key in seen:
            continue
        seen.add(key)
        ordered.append(candidate)
    return ordered


def filter_excluded_ous(users: list[ADUserRecord], exclude_ous: list[str]) -> list[ADUserRecord]:
    if not exclude_ous:
        return users
    return [user for user in users if not any(is_under_ou(user.dn, ou) for ou in exclude_ous if ou.strip())]
