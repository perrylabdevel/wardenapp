from __future__ import annotations

from app.transform.cloud_alias_scan import apply_exo_precheck_to_findings, summarize_cloud_alias_findings
from app.transform.exo_script import build_batch_fetch_mailbox_script, parse_batch_fetch_output


def test_parse_batch_fetch_output_collects_proxies() -> None:
    output = """WARDEN_MAILBOX_START:alyssa.smith@mvsu.edu
WARDEN_PROXY:alyssa.smith@mvsu.edu:SMTP:alyssa.smith@mvsu.edu
WARDEN_PROXY:alyssa.smith@mvsu.edu:smtp:alyssa.smith@mvsu.onmicrosoft.com
WARDEN_MAILBOX_OK:alyssa.smith@mvsu.edu
WARDEN_MAILBOX_START:missing@mvsu.edu
WARDEN_MAILBOX_FAIL:missing@mvsu.edu:Mailbox not found
"""
    parsed = parse_batch_fetch_output(output)
    assert parsed["alyssa.smith@mvsu.edu"] == [
        "SMTP:alyssa.smith@mvsu.edu",
        "smtp:alyssa.smith@mvsu.onmicrosoft.com",
    ]
    assert "Mailbox not found" in str(parsed["missing@mvsu.edu"])


def test_batch_fetch_script_contains_identities() -> None:
    script = build_batch_fetch_mailbox_script(
        ["a@mvsu.edu", "b@mvsu.edu"],
        app_id="app",
        certificate_thumbprint="THUMB",
        organization="mvsu.onmicrosoft.com",
    )
    assert "Write-Output ('WARDEN_MAILBOX_START:' + 'a@mvsu.edu')" in script
    assert "Get-Mailbox -Identity 'b@mvsu.edu'" in script


def test_apply_exo_precheck_marks_graph_lag() -> None:
    finding = {
        "category": "MISSPELLING",
        "status": "STALE_ONMICROSOFT",
        "mail": "alyssa.smith@mvsu.edu",
        "user_principal_name": "alyssa.smith@mvsu.edu",
        "actionable": True,
    }
    exo_results = {
        "alyssa.smith@mvsu.edu": [
            "SMTP:alyssa.smith@mvsu.edu",
            "smtp:alyssa.smith@mvsu.onmicrosoft.com",
        ],
    }
    rows = apply_exo_precheck_to_findings(
        [finding],
        exo_results,
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert rows[0]["category"] == "GRAPH_LAG"
    assert rows[0]["actionable"] is False
    assert rows[0]["graph_category"] == "MISSPELLING"


def test_apply_exo_precheck_keeps_stale_when_exo_differs() -> None:
    finding = {
        "category": "MISSPELLING",
        "status": "STALE_ONMICROSOFT",
        "mail": "alyssa.smith@mvsu.edu",
        "user_principal_name": "alyssa.smith@mvsu.edu",
        "actionable": True,
    }
    exo_results = {
        "alyssa.smith@mvsu.edu": [
            "SMTP:alyssa.smith@mvsu.edu",
            "smtp:alyssa.smtih@mvsu.onmicrosoft.com",
        ],
    }
    rows = apply_exo_precheck_to_findings(
        [finding],
        exo_results,
        onmicrosoft_domain="mvsu.onmicrosoft.com",
    )
    assert rows[0]["category"] == "MISSPELLING"
    assert rows[0]["actionable"] is True
    assert rows[0]["exo_precheck"] == "stale"


def test_summarize_includes_actionable_and_graph_lag() -> None:
    findings = [
        {"category": "MISSPELLING", "actionable": True, "account_enabled": True},
        {"category": "GRAPH_LAG", "actionable": False, "account_enabled": True},
    ]
    summary = summarize_cloud_alias_findings(findings, users_scanned=10)
    assert summary["ACTIONABLE"] == 1
    assert summary["GRAPH_LAG"] == 1
