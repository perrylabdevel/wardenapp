from __future__ import annotations

import pytest

from app.transform.auth_phone import (
    assess_auth_phone_risk,
    is_phone_based_method,
    normalize_auth_phone,
    plan_auth_phone_update,
    summarize_auth_phones,
)

PHONE_METHOD = {"@odata.type": "#microsoft.graph.phoneAuthenticationMethod", "phoneNumber": "+1 6625551212"}
AUTHENTICATOR_METHOD = {"@odata.type": "#microsoft.graph.microsoftAuthenticatorAuthenticationMethod"}
PASSWORD_METHOD = {"@odata.type": "#microsoft.graph.passwordAuthenticationMethod"}
EMAIL_METHOD = {"@odata.type": "#microsoft.graph.emailAuthenticationMethod"}


def test_normalize_auth_phone_us_ten_digit() -> None:
    assert normalize_auth_phone("6625551212") == "+1 6625551212"


def test_normalize_auth_phone_us_formatted() -> None:
    assert normalize_auth_phone("(662) 555-1212") == "+1 6625551212"


def test_normalize_auth_phone_international() -> None:
    assert normalize_auth_phone("+1 6625551212") == "+1 6625551212"


def test_plan_auth_phone_update_create_when_missing() -> None:
    plan = plan_auth_phone_update([], phone_number="6625551212")
    assert plan.action == "create"
    assert plan.phone_number == "+1 6625551212"
    assert plan.current_phone_number == ""


def test_plan_auth_phone_update_update_when_present() -> None:
    plan = plan_auth_phone_update(
        [{"phoneType": "mobile", "phoneNumber": "+1 6625550000", "id": "3179e48a-750b-4051-897c-87b9720928f7"}],
        phone_number="6625551212",
    )
    assert plan.action == "update"
    assert plan.current_phone_number == "+1 6625550000"
    assert plan.phone_number == "+1 6625551212"


def test_plan_auth_phone_update_noop_when_same() -> None:
    plan = plan_auth_phone_update(
        [{"phoneType": "mobile", "phoneNumber": "+1 6625551212"}],
        phone_number="6625551212",
    )
    assert plan.action == "noop"


def test_summarize_auth_phones() -> None:
    rows = summarize_auth_phones(
        [
            {
                "phoneType": "mobile",
                "phoneNumber": "+1 6625551212",
                "smsSignInState": "notConfigured",
                "id": "3179e48a-750b-4051-897c-87b9720928f7",
            }
        ]
    )
    assert rows == [
        {
            "phone_type": "mobile",
            "phone_number": "+1 6625551212",
            "sms_sign_in_state": "notConfigured",
            "method_id": "3179e48a-750b-4051-897c-87b9720928f7",
        }
    ]


def test_normalize_auth_phone_rejects_empty() -> None:
    with pytest.raises(ValueError, match="required"):
        normalize_auth_phone("   ")


@pytest.mark.parametrize(
    "value,expected",
    [
        ("sms", True),
        ("voiceMobile", True),
        ("Sms", True),
        ("push", False),
        ("oath", False),
        # Authenticator, despite the name containing "phone".
        ("PhoneAppNotification", False),
        ("PhoneAppOTP", False),
        ("", False),
    ],
)
def test_is_phone_based_method(value: str, expected: bool) -> None:
    assert is_phone_based_method(value) is expected


def test_risk_critical_when_phone_is_only_mfa_method() -> None:
    # Password is a first factor and email is SSPR-only, so neither is a fallback.
    risk = assess_auth_phone_risk([PASSWORD_METHOD, EMAIL_METHOD, PHONE_METHOD], {})
    assert risk.severity == "critical"
    assert risk.phone_is_only_mfa is True
    assert risk.requires_acknowledgement is True
    assert any("ONLY registered MFA method" in w for w in risk.warnings)


def test_risk_warning_when_phone_is_the_effective_method() -> None:
    risk = assess_auth_phone_risk(
        [PHONE_METHOD, AUTHENTICATOR_METHOD],
        {"userPreferredMethodForSecondaryAuthentication": "sms"},
    )
    assert risk.severity == "warning"
    assert risk.phone_is_only_mfa is False
    assert risk.effective_method_is_phone is True
    assert risk.requires_acknowledgement is True


def test_risk_info_when_system_preferred_overrides_phone() -> None:
    """A real tenant state: prefers SMS, but Authenticator push wins."""
    risk = assess_auth_phone_risk(
        [PHONE_METHOD, AUTHENTICATOR_METHOD],
        {
            "userPreferredMethodForSecondaryAuthentication": "sms",
            "systemPreferredAuthenticationMethod": "PhoneAppNotification",
            "isSystemPreferredAuthenticationMethodEnabled": True,
        },
    )
    assert risk.severity == "info"
    assert risk.phone_is_preferred is True
    assert risk.effective_method_is_phone is False
    assert risk.requires_acknowledgement is False
    assert any("takes precedence" in w for w in risk.warnings)


def test_risk_reports_fallback_methods() -> None:
    risk = assess_auth_phone_risk([PHONE_METHOD, AUTHENTICATOR_METHOD], {})
    assert risk.other_mfa_methods == ("microsoftAuthenticator",)
    assert any("Fallback MFA methods" in w for w in risk.warnings)


def test_risk_missing_preferences_still_assessed() -> None:
    """signInPreferences is beta-only; absence must not mask a lockout risk."""
    risk = assess_auth_phone_risk([PHONE_METHOD], None)
    assert risk.severity == "critical"
    assert risk.preferred_method == ""
