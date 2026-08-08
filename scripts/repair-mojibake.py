"""Undo a UTF-8-read-as-Windows-1252 round trip in a text file.

Windows PowerShell 5.1's `Get-Content -Raw` decodes with the locale code page.
A cutover script that read config.yaml that way and wrote it back as UTF-8
double-encoded every non-ASCII character in it - so the SSO subject line became

    Your MVSU SSO account a-hat-euro-dash login instructions

which is what a real em-dash looks like after the round trip. The damage is in
the file, not in how Warden reads it: `load_yaml_config` opens as UTF-8 and
always has.

This reverses exactly that transformation, and refuses to touch anything else.
Encode the text back to cp1252 and decode it as UTF-8: if it round-trips, the
result is the original. If it does not, the file was not corrupted this way and
nothing is written.

    python scripts/repair-mojibake.py config.yaml            # report only
    python scripts/repair-mojibake.py config.yaml --write    # fix it
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

#: The signatures a cp1252 round trip leaves behind. Anything else is not this
#: bug, and guessing at it would risk corrupting a file that is merely unusual.
MARKERS = ("Ã", "â€", "Â", "Ð", "Ñ")


def repair(text: str) -> str | None:
    """The original text, or None when this is not a cp1252 round trip."""
    if not any(marker in text for marker in MARKERS):
        return None
    try:
        candidate = text.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return None
    # Reversible in both directions, or it is not the transformation we think.
    if candidate.encode("utf-8").decode("cp1252") != text:
        return None
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--write", action="store_true", help="apply the repair")
    args = parser.parse_args(argv)

    text = args.path.read_text(encoding="utf-8-sig")
    fixed = repair(text)

    if fixed is None:
        print(f"{args.path}: no cp1252 round-trip damage found. Nothing to do.")
        return 0

    changed = [
        (before, after)
        for before, after in zip(text.splitlines(), fixed.splitlines())
        if before != after
    ]
    print(f"{args.path}: {len(changed)} line(s) would change\n")
    for before, after in changed:
        print(f"  - {before.strip()}")
        print(f"  + {after.strip()}\n")

    if not args.write:
        print("Report only. Re-run with --write to apply.")
        return 0

    backup = args.path.with_suffix(args.path.suffix + ".mojibake-backup")
    shutil.copy2(args.path, backup)
    # No BOM: Warden reads UTF-8 explicitly and other tools need not cope with one.
    args.path.write_text(fixed, encoding="utf-8")
    print(f"Repaired. Previous file kept at {backup}")
    print("Restart Warden for the change to take effect.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
