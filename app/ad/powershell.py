"""Putting values into generated PowerShell — the one place it is done.

Every script Warden runs on the sync host, a domain controller or Exchange
Online is text built in Python, and some of what goes into it came from a
request: a distinguished name, a connector name, a mailbox identity, an object
GUID. A value that can end the string it sits in can run code wherever the
script runs, and the AD Connect server is the most privileged machine Warden
reaches.

**Single quotes are the only way in.** A single-quoted PowerShell string expands
nothing — no `$var`, no `$(...)`, no backtick escapes — so the only character
that matters inside one is the character that ends it. That is not just ASCII
`'`: the tokenizer also accepts the typographic quotes U+2018, U+2019, U+201A
and U+201B as single-quote delimiters (`SpecialChars.IsSingleQuote`). Doubling
only the ASCII one — which is what four separate copies of this helper did —
left `x’; <command>; #` free to close the string and run the rest.

Doubling *each* of the five, as PowerShell's own
`CodeGeneration.EscapeSingleQuotedStringContent` does, keeps the value intact:
inside a single-quoted string any two adjacent quote characters read as one
literal quote (the first of the pair), so the string means exactly what the
caller passed and cannot end early.

Never put a request value inside a double-quoted string or an expandable
here-string (`@" ... "@`): those evaluate `$(...)`, and no escaping here makes
that safe. Build the text with single-quoted pieces and `+` instead.
"""

from __future__ import annotations

import re
import uuid

#: Every character PowerShell's tokenizer accepts as a single-quote delimiter.
SINGLE_QUOTE_CHARS = ("'", "‘", "’", "‚", "‛")


def ps_escape_single_quoted(value: object) -> str:
    """The content of a single-quoted PowerShell string meaning `value`.

    Doubles every single-quote character. The caller supplies the surrounding
    quotes; use `ps_quote` unless the quotes are already in a template.
    """
    text = str(value)
    if "\x00" in text:
        # Windows truncates a command line (and some hosts a script) at NUL,
        # which would cut the closing quote off. Nothing legitimate has one.
        raise ValueError("A value passed to PowerShell contains a NUL character.")
    for quote in SINGLE_QUOTE_CHARS:
        text = text.replace(quote, quote + quote)
    return text


def ps_quote(value: object) -> str:
    """A complete single-quoted PowerShell string literal meaning `value`."""
    return "'" + ps_escape_single_quoted(value) + "'"


# A Windows or POSIX path to an executable: drive letters, separators, spaces,
# dots, dashes, underscores and parentheses ("Program Files (x86)"). Nothing
# that PowerShell gives meaning to — no quote, `$`, backtick, `;`, `&` or `|`.
_EXECUTABLE_PATH = re.compile(r"^[A-Za-z0-9 _.:\\/()\-]+$")


def safe_executable_path(path: object) -> str:
    """`path`, refused unless it can be pasted into any script position.

    `adsync.powershell_path` is configuration, but it lands inside an expandable
    here-string on the sync host (the scheduled-task launcher), where even a
    correctly quoted value would be evaluated. A path has no business carrying
    a character that could do that, so this refuses rather than escapes.
    """
    text = str(path or "").strip()
    if not text or not _EXECUTABLE_PATH.match(text):
        raise ValueError(
            f"powershell_path {text!r} is not a plain executable path "
            "(letters, digits, spaces and . _ - : \\ / ( ) only)."
        )
    return text


def normalize_guid(value: object) -> str:
    """A GUID in canonical `xxxxxxxx-xxxx-...` form, or ValueError.

    Accepts the braced and unbraced spellings AD and PowerShell print. Anything
    that does not parse as a GUID is refused before it reaches a script.
    """
    text = str(value or "").strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    try:
        return str(uuid.UUID(text))
    except ValueError:
        raise ValueError(f"{text!r} is not a GUID.") from None
