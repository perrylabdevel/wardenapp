"""Request values must not be able to end the PowerShell string they sit in.

Warden generates PowerShell that runs on the AD Connect server, a domain
controller and Exchange Online, and some of what goes into it is request input
(a DN, a mailbox identity, a GUID, a connector name). These tests check the
quoting against a model of PowerShell's own tokenizer rather than against the
helper's output, because the bug they guard against was a helper whose output
looked right: it doubled ASCII `'` and missed the four typographic quotes the
tokenizer also accepts as a single-quote delimiter.
"""

from __future__ import annotations

import pytest

from app.ad.powershell import (
    normalize_guid,
    ps_escape_single_quoted,
    ps_quote,
    safe_executable_path,
)

# PowerShell's own list (SpecialChars.IsSingleQuote), written out here rather
# than imported, so the model of the tokenizer cannot shrink along with the
# helper it is checking.
SINGLE_QUOTE_CHARS = ("'", "\u2018", "\u2019", "\u201a", "\u201b")

# Payloads that try to leave a single-quoted string, one per quote character,
# plus the double-quote / subexpression shape that only matters if a value ever
# lands in an expandable string.
HOSTILE = [
    "x'; Invoke-Pwn; #",
    "x\u2018; Invoke-Pwn; #",
    "x\u2019; Invoke-Pwn; #",
    "x\u201a; Invoke-Pwn; #",
    "x\u201b; Invoke-Pwn; #",
    "x'\u2019'; Invoke-Pwn; #",
    "''''",
    "\u2019",
    'x"; Invoke-Pwn; "$(Invoke-Pwn)`n',
    "CN=O\\'Brien\\, Pat,OU=Students,DC=mvsu,DC=edu",
    "",
]


def read_single_quoted(text: str, start: int) -> tuple[str, int]:
    """PowerShell's single-quoted string rules: (value, index after the close).

    `text[start]` must be a single-quote character. Inside, two adjacent quote
    characters of any of the five kinds are one literal (the first), and a lone
    one ends the string. Nothing else is special.
    """
    assert text[start] in SINGLE_QUOTE_CHARS
    value: list[str] = []
    i = start + 1
    while i < len(text):
        char = text[i]
        if char in SINGLE_QUOTE_CHARS:
            if i + 1 < len(text) and text[i + 1] in SINGLE_QUOTE_CHARS:
                value.append(char)
                i += 2
                continue
            return "".join(value), i + 1
        value.append(char)
        i += 1
    raise AssertionError("unterminated single-quoted string")


def code_outside_single_quotes(script: str) -> str:
    """The script with every single-quoted literal removed — what PowerShell parses as code."""
    out: list[str] = []
    i = 0
    while i < len(script):
        if script[i] in SINGLE_QUOTE_CHARS:
            _, i = read_single_quoted(script, i)
            out.append("''")
            continue
        out.append(script[i])
        i += 1
    return "".join(out)


@pytest.mark.parametrize("value", HOSTILE)
def test_quoted_value_round_trips_and_closes_where_it_should(value: str) -> None:
    literal = ps_quote(value)
    parsed, end = read_single_quoted(literal, 0)
    assert parsed == value
    assert end == len(literal), "the string ended early — the rest would run as code"


def test_every_quote_character_is_doubled() -> None:
    for quote in SINGLE_QUOTE_CHARS:
        assert ps_escape_single_quoted(f"a{quote}b") == f"a{quote}{quote}b"


def test_nul_is_refused() -> None:
    with pytest.raises(ValueError):
        ps_quote("a\x00b")


@pytest.mark.parametrize("value", HOSTILE)
def test_sync_diagnostic_script_keeps_the_dn_inside_its_string(value: str) -> None:
    from app.ad.sync import _object_diagnostic_script

    script = _object_diagnostic_script(value)
    marker = "$dn = "
    start = script.index(marker) + len(marker)
    parsed, end = read_single_quoted(script, start)
    assert parsed == value
    assert script[end] == "\n"
    assert "Invoke-Pwn" not in code_outside_single_quotes(script)


@pytest.mark.parametrize("value", HOSTILE)
def test_sync_heal_script_keeps_connector_and_attribute_inside_strings(value: str) -> None:
    from app.ad import sync

    for action in sync.HEAL_ACTION_SCRIPTS:
        try:
            script = sync._heal_script(action, connector=value, attribute=value)
        except sync.AdSyncError:
            continue
        assert "Invoke-Pwn" not in code_outside_single_quotes(script), action


@pytest.mark.parametrize("value", HOSTILE)
def test_exo_scripts_never_put_an_identity_in_code(value: str) -> None:
    from app.ad.exo import build_fetch_mailbox_script
    from app.transform.exo_script import (
        CloudAliasPlan,
        build_alias_fix_script,
        build_batch_alias_fix_script,
        build_batch_fetch_mailbox_script,
    )

    plan = CloudAliasPlan(identity=value, add=[f"smtp:{value}"], remove=[f"smtp:{value}"])
    scripts = [
        build_fetch_mailbox_script(value, app_id="a", certificate_thumbprint="t", organization="o"),
        build_batch_fetch_mailbox_script([value], app_id="a", certificate_thumbprint="t", organization="o"),
        build_alias_fix_script(plan, app_id="a", certificate_thumbprint="t", organization="o"),
        build_batch_alias_fix_script([plan], app_id="a", certificate_thumbprint="t", organization="o"),
    ]
    for script in scripts:
        code = code_outside_single_quotes(script)
        assert "Invoke-Pwn" not in code
        # Nothing request-derived may sit in a double-quoted (expandable) string.
        assert "WARDEN_MAILBOX_START:" + value not in code


def test_batch_fetch_markers_still_parse() -> None:
    from app.transform.exo_script import parse_batch_alias_output

    output = "WARDEN_MAILBOX_START:a@mvsu.edu\nWARDEN_MAILBOX_OK:a@mvsu.edu\n"
    assert parse_batch_alias_output(output) == {"a@mvsu.edu": "OK"}


@pytest.mark.parametrize(
    "value",
    ["x'; Invoke-Pwn; #", "aaaa", "{not-a-guid}", "00000000-0000-0000-0000-00000000000g", ""],
)
def test_restore_refuses_anything_but_a_guid(value: str) -> None:
    from app.ad.recycle_bin import build_restore_ad_object_script

    with pytest.raises(ValueError):
        build_restore_ad_object_script(value)


def test_restore_accepts_both_guid_spellings() -> None:
    guid = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"
    assert normalize_guid(guid) == guid.lower()
    assert normalize_guid("{" + guid + "}") == guid.lower()


@pytest.mark.parametrize(
    "path",
    [
        "powershell.exe",
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        r"C:\Program Files (x86)\PowerShell\7\pwsh.exe",
        "/usr/bin/pwsh",
    ],
)
def test_plain_powershell_paths_are_accepted(path: str) -> None:
    assert safe_executable_path(path) == path


@pytest.mark.parametrize(
    "path",
    ["powershell.exe'; Invoke-Pwn; '", "pwsh$(Invoke-Pwn)", "pwsh`n", "a;b", "a&b", "", "pwsh\u2019"],
)
def test_powershell_paths_with_syntax_are_refused(path: str) -> None:
    with pytest.raises(ValueError):
        safe_executable_path(path)


def test_scheduled_task_hop_refuses_a_hostile_powershell_path() -> None:
    from app.ad import sync

    with pytest.raises(sync.AdSyncError):
        sync._winrm_invoke_script_via_scheduled_task(
            "mvsu-azure",
            "Write-Output 'hi'",
            powershell_path="powershell.exe'; Invoke-Pwn; '",
            timeout_seconds=30,
            bind_user="u",
            bind_password="p",
            adsync={},
        )


def test_adsync_script_accepts_only_the_two_policies() -> None:
    from app.ad import sync

    assert "-PolicyType Delta" in sync._adsync_script("Delta")
    with pytest.raises(sync.AdSyncError):
        sync._adsync_script("Delta; Invoke-Pwn")


# ---------- diagnose_sync: the DN must be an account AD has ----------


class _Summary:
    def __init__(self, dn: str) -> None:
        self.dn = dn


class _Client:
    def __init__(self, known: dict[str, str]) -> None:
        self.known = known
        self.asked: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def find_user_by_dn(self, dn: str):
        self.asked.append(dn)
        canonical = self.known.get(dn.lower())
        return _Summary(canonical) if canonical else None


def _editor(monkeypatch, client):
    from app.services.user_editor_service import UserEditorService

    service = UserEditorService()
    monkeypatch.setattr(service, "reload_config", lambda: None)
    monkeypatch.setattr(service, "_ad_client", lambda: client)
    service.editor_cfg = {"enabled": True}
    service.config = {"adsync": {"enabled": True, "execution": "local"}}
    return service


def test_diagnose_sync_refuses_a_dn_ad_does_not_have(monkeypatch) -> None:
    from app.ad import sync

    ran: list[str] = []
    monkeypatch.setattr(sync, "diagnose_object_sync", lambda dn, **kw: ran.append(dn))
    service = _editor(monkeypatch, _Client({}))

    with pytest.raises(ValueError, match="No AD account"):
        service.diagnose_sync("x\u2019; Invoke-Pwn; #")
    assert ran == [], "a script was built for a DN that is not an account"


def test_diagnose_sync_passes_ads_spelling_of_the_dn(monkeypatch) -> None:
    from app.ad import sync

    canonical = "CN=Pat Smith,OU=Students,DC=mvsu,DC=edu"
    ran: list[str] = []

    def fake_diagnose(dn, **kw):
        ran.append(dn)
        raise sync.AdSyncError("stop here")

    monkeypatch.setattr(sync, "diagnose_object_sync", fake_diagnose)
    service = _editor(monkeypatch, _Client({canonical.lower(): canonical}))

    with pytest.raises(ValueError, match="stop here"):
        service.diagnose_sync("  cn=pat smith,ou=students,dc=mvsu,dc=edu  ")
    assert ran == [canonical]
