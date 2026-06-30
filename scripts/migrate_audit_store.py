"""One-time migration for the audit/report store.

Moves inline `rows` out of each legacy `{job_id}.json` into a gzip sidecar
`{job_id}-rows.json.gz`, rewrites the JSON as small metadata (with row/issue
counts), and rebuilds `_index.json` so the history list is fast.

Safe to run repeatedly — already-migrated jobs are skipped. The app also works
without running this (it self-heals the index and reads both old and new
layouts); this script just reclaims the disk and pre-warms the index.

Usage:
    cd C:/Users/admin/Projects/argos-ad-importer
    .venv/Scripts/activate
    PYTHONPATH=. python scripts/migrate_audit_store.py
"""

from __future__ import annotations

import gzip
import json
import os
import sys
from pathlib import Path

# Allow running directly (python scripts/migrate_audit_store.py) without PYTHONPATH.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.audit.logger import INDEX_FILENAME, AuditLogger, _atomic_write_text
from app.config import load_yaml_config, project_root


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.glob("*") if p.is_file())


def migrate() -> None:
    config = load_yaml_config(project_root() / "config.yaml")
    audit_dir = project_root() / config["paths"]["audit"]
    if not audit_dir.exists():
        print(f"No audit dir at {audit_dir}")
        return

    before = _dir_size(audit_dir)
    migrated = 0
    skipped = 0

    for json_path in sorted(audit_dir.glob("*.json")):
        if json_path.name == INDEX_FILENAME:
            continue
        try:
            with json_path.open(encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError):
            print(f"  ! skipping unreadable {json_path.name}")
            continue

        job_id = payload.get("job_id")
        if not job_id:
            continue

        rows = payload.get("rows")
        if not rows:
            # Already migrated (no inline rows) or genuinely empty.
            skipped += 1
            continue

        rows_path = audit_dir / f"{job_id}-rows.json.gz"
        tmp = rows_path.with_name(f".{rows_path.name}.tmp-{os.getpid()}")
        with gzip.open(tmp, "wt", encoding="utf-8") as handle:
            json.dump(rows, handle)
        os.replace(tmp, rows_path)

        payload["row_count"] = len(rows)
        payload["issue_count"] = len(payload.get("issues", []) or [])
        payload["rows_external"] = True
        payload["rows"] = []
        _atomic_write_text(json_path, json.dumps(payload, indent=2))
        migrated += 1
        print(f"  migrated {job_id} ({len(rows)} rows -> {rows_path.name})")

    # Rebuild the index from the (now small) metadata files.
    audit = AuditLogger(audit_dir)
    jobs = audit.rebuild_index()

    after = _dir_size(audit_dir)
    print()
    print(f"Migrated {migrated} job(s), skipped {skipped} already-migrated.")
    print(f"Index rebuilt with {len(jobs)} job(s).")
    print(f"Audit dir size: {before / 1e6:.1f} MB -> {after / 1e6:.1f} MB")


if __name__ == "__main__":
    migrate()
