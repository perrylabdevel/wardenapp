from __future__ import annotations

import pytest

from app.transform.exo_script import build_alias_fix_script, plan_cloud_alias_fix


def test_plan_flags_stale_onmicrosoft_for_removal() -> None:
    plan = plan_cloud_alias_fix(
        [
            "SMTP:teresa.jones@mvsu.edu",
            "smtp:tamara.jones@mvsu.onmicrosoft.com",
        ],
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        sam="teresa.jones",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert plan.remove == ["smtp:tamara.jones@mvsu.onmicrosoft.com"]
    assert plan.add == ["smtp:teresa.jones@mvsu.onmicrosoft.com"]
    assert plan.has_changes


def test_plan_no_changes_when_alias_correct() -> None:
    plan = plan_cloud_alias_fix(
        [
            "SMTP:adriana.gates@mvsu.edu",
            "smtp:adriana.gates@mvsu.onmicrosoft.com",
        ],
        mail="adriana.gates@mvsu.edu",
        upn="adriana.gates@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert not plan.has_changes


def test_plan_never_touches_regular_domain_aliases() -> None:
    plan = plan_cloud_alias_fix(
        [
            "SMTP:teresa.jones@mvsu.edu",
            "smtp:old.name@mvsu.edu",
            "smtp:teresa.jones@mvsu.onmicrosoft.com",
        ],
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert plan.remove == []
    assert plan.add == []


def test_plan_requires_mail() -> None:
    with pytest.raises(ValueError, match="mail is required"):
        plan_cloud_alias_fix([], mail="", upn="", onmicrosoft_domain="mvsu.onmicrosoft.com")


def test_script_uses_cloud_managed_flow_and_escaping() -> None:
    plan = plan_cloud_alias_fix(
        ["smtp:tamara.o'brien@mvsu.onmicrosoft.com"],
        mail="teresa.o'brien@mvsu.edu",
        upn="teresa.o'brien@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    script = build_alias_fix_script(
        plan,
        app_id="app-123",
        certificate_thumbprint="ABCDEF",
        organization="mvsu.onmicrosoft.com",
    )
    assert "-IsExchangeCloudManaged $true" in script
    assert "finally" in script
    assert "-IsExchangeCloudManaged $false" in script
    assert "Connect-ExchangeOnline -AppId 'app-123'" in script
    assert "teresa.o''brien" in script  # single quotes escaped


def test_script_falls_back_to_interactive_connect() -> None:
    plan = plan_cloud_alias_fix(
        [],
        mail="teresa.jones@mvsu.edu",
        upn="teresa.jones@mvsu.edu",
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    script = build_alias_fix_script(plan)
    assert "Connect-ExchangeOnline  # interactive sign-in" in script
