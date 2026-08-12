"""Inline AD Recycle Bin integration into tracked files.

Run once after granting Modify on the repo (see docs/recycle-bin-config-snippet.yaml).
Replaces the runtime-only patches in recycle_authz.py and sync_remediation_routes.py.

Usage:
    python scripts/integrate_ad_recycle_bin.py
    python scripts/integrate_ad_recycle_bin.py --check
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run_patch(name: str) -> bool:
    script = ROOT / "scripts" / f"_patch_{name}.py"
    if not script.exists():
        print(f"skip {name}: {script.name} not found")
        return True
    print(f"running {script.name}…")
    result = subprocess.run([sys.executable, str(script)], cwd=ROOT, check=False)
    return result.returncode == 0


def _recycle_bin_block_from_snippet(snippet_path: Path) -> str:
    """Return ad_audit.recycle_bin YAML (two-space indent) from the docs snippet."""
    raw = snippet_path.read_text(encoding="utf-8")
    # Strip comment lines so the anchor split is unambiguous.
    lines = [line for line in raw.splitlines() if not line.lstrip().startswith("#")]
    body = "\n".join(lines).strip()
    if not body.startswith("recycle_bin:"):
        raise ValueError(f"{snippet_path}: expected top-level recycle_bin block")
    if "recycle_bin:  " in body or "recycle_bin: " in body.splitlines()[0]:
        raise ValueError(
            f"{snippet_path}: recycle_bin keys must be nested — "
            "use 'recycle_bin:' on its own line"
        )
    # Snippet is recycle_bin: + four-space children; ad_audit needs two-space indent.
    indented = "\n".join(
        ("  " + line if line.strip() else line) for line in body.splitlines()
    )
    return indented.rstrip() + "\n"


def _patch_config_example() -> bool:
    path = ROOT / "config.example.yaml"
    text = path.read_text(encoding="utf-8")
    snippet = ROOT / "docs" / "recycle-bin-config-snippet.yaml"
    try:
        insert = _recycle_bin_block_from_snippet(snippet)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return False
    marker = "  non_person:\n"
    if "recycle_bin:" in text:
        print("config.example.yaml already has recycle_bin")
        return True
    if marker not in text:
        print("config.example.yaml: could not find non_person anchor", file=sys.stderr)
        return False
    path.write_text(text.replace(marker, insert + marker), encoding="utf-8")
    print("patched config.example.yaml")
    return True


def _remove_runtime_registration() -> bool:
    path = ROOT / "app" / "api" / "sync_remediation_routes.py"
    text = path.read_text(encoding="utf-8")
    start = text.find("\ndef _register_recycle_routes()")
    if start == -1:
        print("sync_remediation_routes.py: runtime recycle registration already removed")
        return True
    end = text.find("\n_register_recycle_routes()", start)
    if end == -1:
        print("sync_remediation_routes.py: could not find registration call", file=sys.stderr)
        return False
    end = text.find("\n", end + 1)
    path.write_text(text[:start] + text[end:], encoding="utf-8")
    print("removed runtime recycle registration from sync_remediation_routes.py")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Report whether inline integration is already present",
    )
    args = parser.parse_args()

    permissions = ROOT / "app" / "security" / "permissions.py"
    inline = "AD_RECYCLE_VIEW" in permissions.read_text(encoding="utf-8")
    if args.check:
        print("inline permissions:", "yes" if inline else "no")
        return 0 if inline else 1

    for name in ("permissions_recycle", "routes_recycle", "tags_recycle", "index_recycle"):
        if not _run_patch(name):
            return 1
    if not _patch_config_example():
        return 1
    if not _remove_runtime_registration():
        return 1
    print("Done. Re-run: pytest -q tests/test_recycle_authz.py tests/test_security_authz.py::test_every_registered_route_is_classified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
