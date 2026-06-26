from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.audit.csv_report import write_ad_audit_results_csv, write_issues_csv, write_results_csv, write_summary_csv


@dataclass
class ImportJob:
    job_id: str
    created_at: str
    dry_run: bool
    run_type: str = "import"
    source_files: list[str] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)
    rows: list[dict[str, Any]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    target_ou: str = ""
    adsync: dict[str, Any] | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "created_at": self.created_at,
            "run_type": self.run_type,
            "dry_run": self.dry_run,
            "source_files": self.source_files,
            "target_ou": self.target_ou,
            "summary": self.summary,
            "rows": self.rows,
            "issues": self.issues,
            "adsync": self.adsync,
            "reports": self.report_paths(),
        }

    def report_paths(self) -> dict[str, str]:
        base = self.job_id
        paths = {
            "results_csv": f"{base}-results.csv",
            "summary_csv": f"{base}-summary.csv",
        }
        if self.issues:
            paths["issues_csv"] = f"{base}-issues.csv"
        return paths


class AuditLogger:
    def __init__(self, audit_dir: Path) -> None:
        self.audit_dir = audit_dir
        self.audit_dir.mkdir(parents=True, exist_ok=True)

    def create_job(
        self,
        *,
        dry_run: bool,
        source_files: list[str],
        run_type: str = "import",
        target_ou: str = "",
    ) -> ImportJob:
        return ImportJob(
            job_id=str(uuid.uuid4()),
            created_at=datetime.now(timezone.utc).isoformat(),
            dry_run=dry_run,
            run_type=run_type,
            source_files=source_files,
            target_ou=target_ou,
        )

    def save_job(self, job: ImportJob) -> dict[str, Path]:
        json_path = self.audit_dir / f"{job.job_id}.json"
        results_csv = self.audit_dir / f"{job.job_id}-results.csv"
        summary_csv = self.audit_dir / f"{job.job_id}-summary.csv"
        issues_csv = self.audit_dir / f"{job.job_id}-issues.csv"

        with json_path.open("w", encoding="utf-8") as handle:
            json.dump(job.to_payload(), handle, indent=2)

        write_summary_csv(summary_csv, job.to_payload())
        if job.run_type in {"ad_audit", "ad_compare", "ad_remediate"}:
            write_ad_audit_results_csv(results_csv, job.rows)
        else:
            write_results_csv(results_csv, job.rows)
        paths: dict[str, Path] = {
            "json": json_path,
            "results_csv": results_csv,
            "summary_csv": summary_csv,
        }
        if job.issues:
            write_issues_csv(issues_csv, job.issues)
            paths["issues_csv"] = issues_csv
        return paths

    def load_job(self, job_id: str) -> ImportJob | None:
        json_path = self.audit_dir / f"{job_id}.json"
        if not json_path.exists():
            return None
        with json_path.open(encoding="utf-8") as handle:
            payload = json.load(handle)
        return ImportJob(
            job_id=payload["job_id"],
            created_at=payload["created_at"],
            dry_run=payload["dry_run"],
            run_type=payload.get("run_type", "import"),
            source_files=payload.get("source_files", []),
            summary=payload.get("summary", {}),
            rows=payload.get("rows", []),
            issues=payload.get("issues", []),
            target_ou=payload.get("target_ou", ""),
            adsync=payload.get("adsync"),
        )

    def append_event(self, job: ImportJob, event: dict[str, Any]) -> None:
        event = {"timestamp": datetime.now(timezone.utc).isoformat(), **event}
        job.rows.append(event)

    def append_issue(self, job: ImportJob, issue: dict[str, Any]) -> None:
        issue = {"timestamp": datetime.now(timezone.utc).isoformat(), **issue}
        job.issues.append(issue)

    def summarize(self, job: ImportJob) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in job.rows:
            status = row.get("status", "UNKNOWN")
            counts[status] = counts.get(status, 0) + 1
        job.summary = counts
        return counts

    def report_file_path(self, job_id: str, report_name: str) -> Path | None:
        job = self.load_job(job_id)
        if job is None:
            return None
        filename = job.report_paths().get(report_name)
        if not filename:
            return None
        path = self.audit_dir / filename
        return path if path.exists() else None

    def list_jobs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        entries: list[tuple[float, dict[str, Any]]] = []
        for path in self.audit_dir.glob("*.json"):
            try:
                with path.open(encoding="utf-8") as handle:
                    payload = json.load(handle)
            except (OSError, json.JSONDecodeError):
                continue
            if not payload.get("job_id"):
                continue
            entries.append((path.stat().st_mtime, self._job_list_item(payload)))
        entries.sort(key=lambda item: item[0], reverse=True)
        return [item for _, item in entries[:limit]]

    @staticmethod
    def _job_list_item(payload: dict[str, Any]) -> dict[str, Any]:
        job_id = payload["job_id"]
        issues = payload.get("issues", [])
        report_keys = ["results_csv", "summary_csv"]
        if issues:
            report_keys.append("issues_csv")
        return {
            "job_id": job_id,
            "created_at": payload.get("created_at", ""),
            "run_type": payload.get("run_type", "import"),
            "dry_run": payload.get("dry_run", False),
            "source_files": payload.get("source_files", []),
            "target_ou": payload.get("target_ou", ""),
            "summary": payload.get("summary", {}),
            "row_count": len(payload.get("rows", [])),
            "issue_count": len(issues),
            "report_urls": {
                key: f"/api/jobs/{job_id}/report/{key.replace('_csv', '')}" for key in report_keys
            },
        }
