"""Windows PowerShell 5.1 reads a .ps1 as ANSI unless it starts with a BOM.

This is not a style rule. A UTF-8 em-dash read as Windows-1252 becomes three
characters, the last of which is byte 0x94 - and in CP1252 that is U+201D, a
right curly quote. PowerShell accepts curly quotes as string delimiters, so an
em-dash inside a double-quoted string silently *terminates the string early*
and everything after it parses as garbage.

That shipped. `Update-Warden.ps1` failed on the server with four parse errors
at lines the author never wrote anything wrong on, and the visible symptom -
"Unexpected token 'Running' in expression or statement" - pointed nowhere near
the em-dash three lines above that actually caused it.

Either property alone is sufficient: a BOM makes 5.1 decode UTF-8 properly, and
pure ASCII is identical under both encodings. This asserts at least one holds
for every script in the repository, because the failure is invisible until a
Windows host runs it, and nothing else in the suite executes PowerShell.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
UTF8_BOM = b"\xef\xbb\xbf"


def _scripts() -> list[Path]:
    return sorted(REPO_ROOT.rglob("*.ps1"))


def test_there_are_powershell_scripts_to_check() -> None:
    """Guards against the glob silently matching nothing."""
    assert _scripts()


@pytest.mark.parametrize("script", _scripts(), ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_script_survives_being_read_as_ansi(script: Path) -> None:
    raw = script.read_bytes()
    if raw.startswith(UTF8_BOM):
        return  # 5.1 decodes it as UTF-8; anything in it is safe.

    offenders = {
        index: byte for index, byte in enumerate(raw) if byte > 127
    }
    assert not offenders, (
        f"{script.relative_to(REPO_ROOT)} has no UTF-8 BOM but contains non-ASCII "
        f"bytes at offsets {sorted(offenders)[:5]}. Windows PowerShell 5.1 will "
        "read them as Windows-1252 - and an em-dash decodes to a curly quote, "
        "which closes any double-quoted string it sits in. Either save with a "
        "UTF-8 BOM or keep the file ASCII-only."
    )


def test_generated_scripts_are_ascii_only() -> None:
    """The same trap, for the scripts Python builds at runtime.

    These never exist as a checked-in `.ps1`, so the glob above cannot see them
    — and `_run_powershell` writes the large ones to a temp file, where 5.1
    applies exactly the ANSI rule that broke the updater. The comments in these
    scripts are prose, and prose here attracts em-dashes.
    """
    from app.ad import sync

    generated = {
        "_sync_health_script": sync._sync_health_script(event_hours=24, runs_per_connector=10),
        "_object_diagnostic_script": sync._object_diagnostic_script("CN=Test,DC=mvsu,DC=edu"),
        "_status_script": sync._status_script(),
        "_adsync_script": sync._adsync_script("Delta"),
    }
    for action in sorted(sync.HEAL_ACTION_SCRIPTS):
        generated[action] = sync._heal_script(action, connector="AAD", attribute="reasonFiltered")

    offenders = {
        name: sorted({char for char in script if ord(char) > 127})
        for name, script in generated.items()
    }
    assert not any(offenders.values()), (
        "generated PowerShell contains non-ASCII characters: "
        f"{ {name: chars for name, chars in offenders.items() if chars} }. "
        "Windows PowerShell 5.1 reads a temp .ps1 as Windows-1252 unless it has a "
        "BOM, and an em-dash decodes to a curly quote that closes the string it "
        "sits in. Keep these scripts ASCII."
    )


def test_temp_scripts_are_written_with_a_bom() -> None:
    """Belt to the ASCII braces, for the scripts built from operator data.

    An EXO batch carries mailbox names, and a name with an accent in it is not
    something a source-code rule can prevent.
    """
    import inspect

    source = inspect.getsource(__import__("app.ad.sync", fromlist=["_run_powershell"])._run_powershell)
    assert 'encoding="utf-8-sig"' in source


def test_the_two_scripts_operators_run_are_ascii_only() -> None:
    """Belt and braces for the ones a human runs during an outage.

    A BOM is one careless editor away from being stripped. These two are the
    recovery path when the console is down, so they do not rely on it.
    """
    for name in ("Update-Warden.ps1", "Initialize-WardenGit.ps1"):
        path = REPO_ROOT / "deploy" / "windows" / name
        body = path.read_bytes().removeprefix(UTF8_BOM)
        assert all(byte < 128 for byte in body), f"{name} is no longer ASCII-only"


# ---------------------------------------------------------------------------
# reading files, not just being one
# ---------------------------------------------------------------------------

GET_CONTENT_RAW = re.compile(r"Get-Content\s+(?!.*-Encoding)[^\r\n|]*-Raw(?![\w-])")


@pytest.mark.parametrize("script", _scripts(), ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_reading_a_file_states_its_encoding(script: Path) -> None:
    """`Get-Content -Raw` without -Encoding decodes with the locale code page.

    Read a UTF-8 file that way, edit it, and write it back with
    `Set-Content -Encoding UTF8` and every non-ASCII character is double-encoded
    *in the file* - permanently, and invisibly until somebody reads the value.

    That happened. `notifications.sso_document.subject` on the pilot host became
    "Your MVSU SSO account a-hat-euro-dash login instructions" because a cutover
    script round-tripped config.yaml through the locale encoding. Warden itself
    was never at fault - it opens config.yaml as UTF-8 both ways.
    """
    body = script.read_text(encoding="utf-8-sig")
    offenders = [
        line.strip()
        for line in body.splitlines()
        if GET_CONTENT_RAW.search(line) and not line.lstrip().startswith("#")
    ]
    assert not offenders, (
        f"{script.relative_to(REPO_ROOT)} reads a file without stating its "
        f"encoding: {offenders}. Add -Encoding UTF8, or the locale code page "
        "silently corrupts every non-ASCII character it round-trips."
    )


def test_set_content_is_not_used_to_rewrite_config_yaml() -> None:
    """PS 5.1's `Set-Content -Encoding UTF8` writes a BOM.

    PyYAML tolerates one, so this is not the corruption above - but a BOM in a
    file that other tools also read is a needless difference, and the .NET call
    that avoids it is no harder to write.
    """
    offenders = []
    for script in _scripts():
        body = script.read_text(encoding="utf-8-sig")
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if "Set-Content" in stripped and "config" in stripped.lower():
                offenders.append(f"{script.relative_to(REPO_ROOT)}: {stripped}")
    assert not offenders, offenders
