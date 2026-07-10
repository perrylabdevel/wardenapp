from __future__ import annotations

from app.transform.cloud_alias_scan import analyze_cloud_user_for_stale_alias, classify_stale_alias
from app.transform.exo_script import plan_cloud_alias_fix


def test_classify_misspelling() -> None:
    category = classify_stale_alias(
        "alyssa.smtih",
        {"alyssa.smith"},
        mail="alyssa.smith@mvsu.edu",
    )
    assert category == "MISSPELLING"


def test_classify_name_order() -> None:
    category = classify_stale_alias(
        "nelson.akira",
        {"akira.nelson"},
        mail="akira.nelson@mvsu.edu",
    )
    assert category == "NAME_ORDER"


def test_classify_domain_glued() -> None:
    category = classify_stale_alias(
        "aaron.doylemvsu.edu",
        {"aaron.doyle"},
        mail="aaron.doyle@mvsu.edu",
    )
    assert category == "DOMAIN_GLUED"


def test_sanitized_apostrophe_not_a_finding() -> None:
    user = {
        "id": "cloud-1",
        "displayName": "A'Tasha Wynn",
        "userPrincipalName": "A'Tasha.Wynn@mvsu.edu",
        "mail": "A'Tasha.Wynn@mvsu.edu",
        "accountEnabled": True,
        "onPremisesSyncEnabled": False,
        "proxyAddresses": [
            "SMTP:A'Tasha.Wynn@mvsu.edu",
            "smtp:A_Tasha.Wynn@mvsu.onmicrosoft.com",
        ],
    }
    finding = analyze_cloud_user_for_stale_alias(user, onmicrosoft_domain="mvsu.onmicrosoft.com")
    assert finding is None


def test_stale_misspelling_finding() -> None:
    user = {
        "id": "cloud-2",
        "displayName": "A'Kayla Smith",
        "userPrincipalName": "alyssa.smith@mvsu.edu",
        "mail": "alyssa.smith@mvsu.edu",
        "accountEnabled": True,
        "onPremisesSyncEnabled": True,
        "proxyAddresses": [
            "SMTP:alyssa.smith@mvsu.edu",
            "smtp:alyssa.smtih@mvsu.onmicrosoft.com",
        ],
    }
    finding = analyze_cloud_user_for_stale_alias(user, onmicrosoft_domain="mvsu.onmicrosoft.com")
    assert finding is not None
    assert finding["category"] == "MISSPELLING"
    assert finding["plan"]["has_changes"] is True


def test_plan_sanitized_skips_remove() -> None:
    plan = plan_cloud_alias_fix(
        ["smtp:A_Tasha.Wynn@mvsu.onmicrosoft.com"],
        mail="A'Tasha.Wynn@mvsu.edu",
        upn="A'Tasha.Wynn@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert not plan.has_changes
