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
