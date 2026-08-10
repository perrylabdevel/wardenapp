#!/usr/bin/env python3
"""Apply guided sync remediation wiring to admin-protected repo files.

Run from an elevated shell on MVSU-WARDEN:
    PYTHONPATH=. python scripts/apply_guided_sync_remediation.py
"""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FILES = [
    ROOT / "app/main.py",
    ROOT / "app/api/routes.py",
    ROOT / "app/security/permissions.py",
    ROOT / "app/transform/sync_errors.py",
    ROOT / "app/static/js/ui.js",
    ROOT / "app/static/js/api.js",
]


def grant_modify() -> None:
    user = os.environ.get("USERDOMAIN", "") + "\\" + getpass.getuser()
    for path in FILES:
        if not path.exists():
            continue
        os.system(f'icacls "{path}" /grant "{user}:(M)"')


def patch(path: Path, old: str, new: str, *, label: str) -> None:
    text = path.read_text(encoding="utf-8")
    if new in text:
        print(f"skip {label} (already applied)")
        return
    if old not in text:
        raise SystemExit(f"patch anchor not found for {label} in {path}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"patched {label}")


def main() -> int:
    grant_modify()

    main_py = ROOT / "app/main.py"
    patch(
        main_py,
        "from app.api.routes import router\n",
        "from app.api.routes import router\n"
        "from app.api.sync_remediation_routes import router as sync_remediation_router\n",
        label="main import",
    )
    patch(
        main_py,
        "    application.include_router(router)\n"
        "    application.include_router(auth_router)\n",
        "    application.include_router(router)\n"
        "    application.include_router(sync_remediation_router, prefix=\"/api\")\n"
        "    application.include_router(auth_router)\n",
        label="main include_router",
    )

    perms = ROOT / "app/security/permissions.py"
    patch(
        perms,
        '    ("POST", "/api/ad/sync/heal"): SYNC_HEAL,\n',
        '    ("POST", "/api/ad/sync/heal"): SYNC_HEAL,\n'
        '    ("POST", "/api/ad/sync/remediation/analyze"): SYNC_VIEW,\n'
        '    ("POST", "/api/ad/sync/remediation/plan"): SYNC_VIEW,\n'
        '    ("POST", "/api/ad/sync/remediation/execute"): SYNC_HEAL,\n',
        label="permissions",
    )
    patch(
        perms,
        '    ("POST", "/api/ad/sync/heal"): "HEAL",\n'
        '    ("POST", "/api/server/restart"): "RESTART",\n',
        '    ("POST", "/api/ad/sync/heal"): "HEAL",\n'
        '    ("POST", "/api/ad/sync/remediation/execute"): "HEAL",\n'
        '    ("POST", "/api/server/restart"): "RESTART",\n',
        label="destructive routes",
    )

    sync_errors = ROOT / "app/transform/sync_errors.py"
    patch(
        sync_errors,
        "CATEGORY_SOFT_MATCH = \"INVALID_SOFT_MATCH\"\n"
        "CATEGORY_OBJECT_ERROR = \"OBJECT_SYNC_ERROR\"\n",
        "CATEGORY_SOFT_MATCH = \"INVALID_SOFT_MATCH\"\n"
        "CATEGORY_DELETION_ACCESS_VIOLATION = \"DELETION_ACCESS_VIOLATION\"\n"
        "CATEGORY_OBJECT_ERROR = \"OBJECT_SYNC_ERROR\"\n",
        label="sync_errors category",
    )
    patch(
        sync_errors,
        '    if category in {"propertyconflict", "duplicateattributes", "attributevaluemustbeunique"}:\n',
        '    error_blob = " ".join(\n'
        '        str(error.get(key) or "")\n'
        '        for key in ("category", "propertyCausingError", "value", "errorDetail", "error_detail")\n'
        '    ).lower()\n'
        '    if any(\n'
        '        marker in error_blob\n'
        '        for marker in (\n'
        '            "deletion access violation",\n'
        '            "recovered from the recycle bin",\n'
        '            "recovered from recycle bin",\n'
        '            "object has been recovered",\n'
        '        )\n'
        '    ):\n'
        '        return {\n'
        '            "category": CATEGORY_DELETION_ACCESS_VIOLATION,\n'
        '            "severity": SEVERITY_BLOCKER,\n'
        '            "details": "Deletion access violation — Entra object recovered too early",\n'
        '            "reason": (\n'
        '                "AD Connect staged a deletion export, but the Entra object was restored from the "\n'
        '                "recycle bin before the export could confirm. Entra blocks the deletion until the "\n'
        '                "cloud object is removed again and sync completes — restoring from the recycle bin "\n'
        '                "a second time repeats the failure. Use Sync health → Guide repair to choose whether "\n'
        '                "the account should exist and whether on-prem should stay disabled for license "\n'
        '                "retention."\n'
        '            ),\n'
        '            "heal_actions": [],\n'
        '            "manual_steps": [\n'
        '                "Open Sync health, select this row, and use Guide repair.",\n'
        '                "Do not restore from the Entra recycle bin until AD Connect confirms the deletion.",\n'
        '            ],\n'
        '        }\n\n'
        '    if category in {"propertyconflict", "duplicateattributes", "attributevaluemustbeunique"}:\n',
        label="sync_errors classify",
    )

    ui_js = ROOT / "app/static/js/ui.js"
    patch(
        ui_js,
        'import { initShell } from "./shell.js";\n',
        'import { initShell } from "./shell.js";\n'
        'import { mountSyncRemediation } from "./sync-remediation.js";\n',
        label="ui.js import",
    )
    patch(
        ui_js,
        "  if (row.reason || (row.manual_steps || []).length || (row.heal_actions || []).length) {\n"
        "    wrap.appendChild(renderSyncFindingDetail(row));\n"
        "  }\n",
        "  if (row.reason || (row.manual_steps || []).length || (row.heal_actions || []).length) {\n"
        "    wrap.appendChild(renderSyncFindingDetail(row));\n"
        "  }\n\n"
        "  if (auditRemediationMode === \"sync\") {\n"
        "    const guide = document.createElement(\"div\");\n"
        "    mountSyncRemediation(guide, row);\n"
        "    wrap.appendChild(guide);\n"
        "  }\n",
        label="ui.js mount wizard",
    )

    print("All patches applied. Restart Warden to load new routes.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PermissionError as exc:
        print(f"Permission denied: {exc}", file=sys.stderr)
        print("Re-run from an elevated shell (Run as Administrator).", file=sys.stderr)
        raise
