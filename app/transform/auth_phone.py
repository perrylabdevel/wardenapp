"""Entra authentication phone (MFA) helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

PhoneType = Literal["mobile", "alternateMobile", "office"]

# Well-known method ids for PATCH when the phone type slot already exists.
PHONE_METHOD_IDS: dict[PhoneType, str] = {
    "mobile": "3179e48a-750b-4051-897c-87b9720928f7",
    "alternateMobile": "b6332ec1-7057-4abe-9331-3d72feddfe41",
    "office": "e37fc753-ff3b-4958-9484-eaa9425c82bc",
}

_DIGITS = re.compile(r"\D+")


@dataclass(frozen=True)
class AuthPhonePlan:
    action: Literal["create", "update", "noop"]
    phone_type: PhoneType
    phone_number: str
    current_phone_number: str
    method_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "phone_type": self.phone_type,
            "phone_number": self.phone_number,
            "current_phone_number": self.current_phone_number,
            "method_id": self.method_id,
        }


def normalize_auth_phone(raw: str, *, default_country_code: str = "1") -> str:
    """Normalize operator input to Graph's +{country} {number} format."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Phone number is required.")

    digits = _DIGITS.sub("", text)
    if not digits:
        raise ValueError("Phone number is required.")

    if text.startswith("+"):
        if len(digits) == 11 and digits.startswith(default_country_code):
            return f"+{default_country_code} {digits[1:]}"
        if len(digits) > 10:
            return f"+{digits[:-10]} {digits[-10:]}"
        raise ValueError("Phone number is too short.")

    if len(digits) == 10:
        return f"+{default_country_code} {digits}"
    if len(digits) == 11 and digits.startswith(default_country_code):
        return f"+{default_country_code} {digits[1:]}"
    raise ValueError("Enter a 10-digit US number or an international number starting with +.")


def _method_phone_type(method: dict[str, Any]) -> PhoneType | None:
    phone_type = str(method.get("phoneType") or "").strip()
    if phone_type in PHONE_METHOD_IDS:
        return phone_type  # type: ignore[return-value]
    return None


def plan_auth_phone_update(
    methods: list[dict[str, Any]],
    *,
    phone_number: str,
    phone_type: PhoneType = "mobile",
) -> AuthPhonePlan:
    normalized = normalize_auth_phone(phone_number)
    current = ""
    has_type = False
    method_id = PHONE_METHOD_IDS[phone_type]
    for method in methods:
        if _method_phone_type(method) != phone_type:
            continue
        has_type = True
        current = str(method.get("phoneNumber") or "").strip()
        method_id = str(method.get("id") or method_id)
        break

    if current == normalized:
        return AuthPhonePlan("noop", phone_type, normalized, current, method_id)
    action: Literal["create", "update"] = "update" if has_type else "create"
    if action == "update":
        method_id = PHONE_METHOD_IDS[phone_type]
    return AuthPhonePlan(action, phone_type, normalized, current, method_id)


# Graph @odata.type values that can satisfy an MFA challenge without a phone.
# Password and email are excluded: password is the first factor, email is SSPR-only.
NON_PHONE_MFA_TYPES = frozenset(
    {
        "#microsoft.graph.microsoftAuthenticatorAuthenticationMethod",
        "#microsoft.graph.passwordlessMicrosoftAuthenticatorAuthenticationMethod",
        "#microsoft.graph.softwareOathAuthenticationMethod",
        "#microsoft.graph.fido2AuthenticationMethod",
        "#microsoft.graph.windowsHelloForBusinessAuthenticationMethod",
        "#microsoft.graph.temporaryAccessPassAuthenticationMethod",
    }
)

PHONE_MFA_TYPE = "#microsoft.graph.phoneAuthenticationMethod"


@dataclass(frozen=True)
class AuthPhoneRisk:
    """Blast radius of changing a user's MFA phone number.

    Writing a phone method through Graph is pre-verified: the number becomes the
    live SMS/voice target immediately, with no confirmation from the user. A wrong
    number therefore hands MFA to whoever owns it.
    """

    severity: Literal["critical", "warning", "info"]
    phone_is_only_mfa: bool
    phone_is_preferred: bool
    effective_method_is_phone: bool
    preferred_method: str
    system_preferred_method: str
    system_preferred_enabled: bool
    other_mfa_methods: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def requires_acknowledgement(self) -> bool:
        return self.severity in {"critical", "warning"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "phone_is_only_mfa": self.phone_is_only_mfa,
            "phone_is_preferred": self.phone_is_preferred,
            "effective_method_is_phone": self.effective_method_is_phone,
            "preferred_method": self.preferred_method,
            "system_preferred_method": self.system_preferred_method,
            "system_preferred_enabled": self.system_preferred_enabled,
            "other_mfa_methods": list(self.other_mfa_methods),
            "warnings": list(self.warnings),
            "requires_acknowledgement": self.requires_acknowledgement,
        }


def is_phone_based_method(value: str) -> bool:
    """Whether an Entra preferred-method name refers to SMS or a voice call.

    Handles both the camelCase Graph enum (`sms`, `voiceMobile`) and the legacy
    display names seen in `systemPreferredAuthenticationMethod` (`PhoneAppNotification`,
    `Sms`), so a rename upstream degrades to a warning rather than a silent miss.
    """
    text = (value or "").strip().lower()
    if not text:
        return False
    if "phoneapp" in text:  # PhoneAppNotification / PhoneAppOTP are Authenticator, not phone
        return False
    return "sms" in text or "voice" in text or text == "phone"


def _friendly_method_name(odata_type: str) -> str:
    name = odata_type.rsplit(".", 1)[-1]
    return name.removesuffix("AuthenticationMethod") or name


def assess_auth_phone_risk(
    methods: list[dict[str, Any]],
    sign_in_preferences: dict[str, Any] | None = None,
) -> AuthPhoneRisk:
    prefs = sign_in_preferences or {}
    preferred = str(prefs.get("userPreferredMethodForSecondaryAuthentication") or "").strip()
    system_preferred = str(prefs.get("systemPreferredAuthenticationMethod") or "").strip()
    system_enabled = bool(prefs.get("isSystemPreferredAuthenticationMethodEnabled"))

    other_methods = tuple(
        sorted(
            _friendly_method_name(str(method.get("@odata.type") or ""))
            for method in methods
            if str(method.get("@odata.type") or "") in NON_PHONE_MFA_TYPES
        )
    )
    has_phone = any(str(m.get("@odata.type") or "") == PHONE_MFA_TYPE for m in methods)
    phone_is_only_mfa = not other_methods

    phone_is_preferred = is_phone_based_method(preferred)
    # System-preferred overrides the user's choice when enabled, so it decides
    # which method a challenge actually lands on.
    if system_enabled and system_preferred:
        effective_is_phone = is_phone_based_method(system_preferred)
    else:
        effective_is_phone = phone_is_preferred

    warnings: list[str] = []
    if phone_is_only_mfa:
        warnings.append(
            "Phone is the ONLY registered MFA method. A wrong number locks this user out "
            "of their account — they will have no way to complete a sign-in challenge."
        )
    if effective_is_phone:
        warnings.append(
            "MFA challenges currently go to the phone, so the new number becomes the live "
            "SMS/voice target immediately. Graph writes are pre-verified — the user is never "
            "asked to confirm it."
        )
    elif phone_is_preferred and system_enabled and system_preferred:
        warnings.append(
            f"The user prefers '{preferred}', but system-preferred '{system_preferred}' takes "
            "precedence, so challenges should still reach an app. Verify the number regardless."
        )
    if has_phone and other_methods:
        warnings.append(f"Fallback MFA methods registered: {', '.join(other_methods)}.")

    if phone_is_only_mfa:
        severity: Literal["critical", "warning", "info"] = "critical"
    elif effective_is_phone:
        severity = "warning"
    else:
        severity = "info"

    return AuthPhoneRisk(
        severity=severity,
        phone_is_only_mfa=phone_is_only_mfa,
        phone_is_preferred=phone_is_preferred,
        effective_method_is_phone=effective_is_phone,
        preferred_method=preferred,
        system_preferred_method=system_preferred,
        system_preferred_enabled=system_enabled,
        other_mfa_methods=other_methods,
        warnings=tuple(warnings),
    )


def summarize_auth_phones(methods: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for method in methods:
        phone_type = _method_phone_type(method)
        if not phone_type:
            continue
        rows.append(
            {
                "phone_type": phone_type,
                "phone_number": str(method.get("phoneNumber") or ""),
                "sms_sign_in_state": str(method.get("smsSignInState") or ""),
                "method_id": str(method.get("id") or ""),
            }
        )
    return rows
