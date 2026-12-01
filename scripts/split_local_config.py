"""Move this host's edits out of config.yaml into config.local.yaml.

config.yaml is tracked. A server that edits it in place (port, redirect URL,
trusted hosts, a switch it is trying) makes every `git pull` that touches the
file stop with "your local changes would be overwritten". config.local.yaml is
gitignored and laid over config.yaml when Warden loads its config, so the same
values there never collide with an update.

This compares the working config.yaml with the committed one (`git show
HEAD:config.yaml`), writes every value that differs into config.local.yaml
(merging with one that already exists), checks that the effective config is
unchanged, and — with --apply — puts config.yaml back to the committed version.

    python scripts/split_local_config.py            # show what would move
    python scripts/split_local_config.py --apply    # do it

Run it from the Warden folder before `git pull`. A key you *deleted* locally
cannot be expressed as an override; the script lists any and stops unless you
pass --force (the committed value then comes back).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import LOCAL_CONFIG_NAME, deep_merge  # noqa: E402


def split(committed: dict[str, Any], working: dict[str, Any], prefix: str = "") -> tuple[dict[str, Any], list[str]]:
    """(overrides that turn `committed` into `working`, keys deleted in `working`)."""
    overrides: dict[str, Any] = {}
    removed: list[str] = []
    for key, value in working.items():
        if key not in committed:
            overrides[key] = value
        elif isinstance(value, dict) and isinstance(committed[key], dict):
            nested, nested_removed = split(committed[key], value, f"{prefix}{key}.")
            if nested:
                overrides[key] = nested
            removed.extend(nested_removed)
        elif committed[key] != value:
            overrides[key] = value
    for key in committed:
        if key not in working:
            removed.append(f"{prefix}{key}")
    return overrides, removed


def _flatten(data: dict[str, Any], prefix: str = "") -> list[str]:
    out: list[str] = []
    for key, value in data.items():
        if isinstance(value, dict) and value:
            out.extend(_flatten(value, f"{prefix}{key}."))
        else:
            out.append(f"{prefix}{key}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write config.local.yaml and restore config.yaml")
    parser.add_argument("--force", action="store_true", help="proceed even if keys were deleted locally")
    args = parser.parse_args()

    config_path = ROOT / "config.yaml"
    local_path = ROOT / LOCAL_CONFIG_NAME
    working = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    try:
        committed_text = subprocess.run(
            ["git", "show", "HEAD:config.yaml"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Could not read the committed config.yaml from git: {exc}")
        return 2
    committed = yaml.safe_load(committed_text) or {}
    existing_local = (
        yaml.safe_load(local_path.read_text(encoding="utf-8")) or {} if local_path.exists() else {}
    )

    overrides, removed = split(committed, working)
    if not overrides and not removed:
        # Same settings, different text: an escape written out by a Settings
        # save, quoting, spacing. Git still calls it a local change and still
        # refuses the pull, so say that and offer the fix rather than "nothing".
        text_differs = subprocess.run(
            ["git", "diff", "--quiet", "--", "config.yaml"], cwd=ROOT
        ).returncode != 0
        if not text_differs:
            print("config.yaml matches the committed version — nothing to move.")
            return 0
        if not args.apply:
            print(
                "config.yaml differs from the committed version in formatting only — every setting "
                "is the same. Git still counts it as a local change and blocks `git pull`.\n"
                "Re-run with --apply to restore the committed file (no setting changes)."
            )
            return 0
        subprocess.run(["git", "checkout", "--", "config.yaml"], cwd=ROOT, check=True)
        print("Restored the committed config.yaml (the difference was formatting only).")
        return 0

    new_local = deep_merge(existing_local, overrides)
    effective_before = deep_merge(working, existing_local)
    effective_after = deep_merge(committed, new_local)

    print(f"{len(_flatten(overrides))} setting(s) differ from the committed config.yaml:")
    for key in _flatten(overrides):
        print(f"  {key}")
    if removed:
        print("\nDeleted locally (cannot be kept as an override; the committed value would return):")
        for key in removed:
            print(f"  {key}")
    if not removed and effective_after != effective_before:
        print("\nRefusing: the effective config would change. Nothing was written.")
        return 1
    if not args.apply:
        print(f"\nDry run. Re-run with --apply to write {LOCAL_CONFIG_NAME} and restore config.yaml.")
        return 0
    if removed and not args.force:
        print("\nStopped because of the deleted keys above. Re-run with --apply --force to proceed anyway.")
        return 1

    header = (
        "# This host's own settings, laid over config.yaml when Warden starts.\n"
        "# Gitignored: a git pull never touches it. Written by scripts/split_local_config.py.\n"
    )
    local_path.write_text(header + yaml.safe_dump(new_local, sort_keys=False, allow_unicode=True), encoding="utf-8")
    subprocess.run(["git", "checkout", "--", "config.yaml"], cwd=ROOT, check=True)
    print(f"\nWrote {local_path.name} and restored config.yaml. `git pull` will no longer collide with these settings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
