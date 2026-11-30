from __future__ import annotations

from app.transform.exo_script import CloudAliasPlan, build_batch_alias_fix_script, parse_batch_alias_output


def test_batch_script_contains_mailbox_markers() -> None:
    plans = [
        CloudAliasPlan(
            identity="a@mvsu.edu",
            add=["smtp:a@mvsu.onmicrosoft.com"],
            remove=["smtp:old@mvsu.onmicrosoft.com"],
        ),
        CloudAliasPlan(
            identity="b@mvsu.edu",
            add=["smtp:b@mvsu.onmicrosoft.com"],
            remove=[],
        ),
    ]
    script = build_batch_alias_fix_script(
        plans,
        app_id="app",
        certificate_thumbprint="THUMB",
        organization="mvsu.onmicrosoft.com",
        stop_after_failures=3,
    )
    # Single-quoted concatenation, never "...{identity}": see test_powershell_quoting.
    assert "Write-Output ('WARDEN_MAILBOX_START:' + 'a@mvsu.edu')" in script
    assert "Write-Output ('WARDEN_MAILBOX_START:' + 'b@mvsu.edu')" in script
    assert script.count("Set-Mailbox") >= 4


def test_parse_batch_alias_output() -> None:
    output = """WARDEN_MAILBOX_START:a@mvsu.edu
WARDEN_MAILBOX_OK:a@mvsu.edu
WARDEN_MAILBOX_START:b@mvsu.edu
WARDEN_MAILBOX_FAIL:b@mvsu.edu:Mailbox not found
"""
    parsed = parse_batch_alias_output(output)
    assert parsed["a@mvsu.edu"] == "OK"
    assert "Mailbox not found" in parsed["b@mvsu.edu"]
