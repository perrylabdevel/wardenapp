from __future__ import annotations

import gzip
import json
import re
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.audit.csv_report import (
    write_ad_audit_results_csv,
    write_issues_csv,
    write_name_lookup_results_csv,
    write_pilot_migration_results_csv,
    write_sync_health_results_csv,
    write_license_roster_results_csv,
    write_results_csv,
    write_student_emails_csv,
    write_summary_csv,
)
from app.audit.student_emails import STUDENT_EMAIL_RUN_TYPES, student_email_entries
from app.file_store import atomic_replace
from app.security.identity import attribution_snapshot

# Process-wide cache of the assembled history list, keyed by the index file path.
# Value is (index_mtime, sorted_items). Invalidated when the index file changes.
_LIST_CACHE: dict[str, tuple[float | None, list[dict[str, Any]]]] = {}
_LIST_CACHE_LOCK = threading.Lock()
# Every read-modify-write of _index.json holds this. Each write is atomic on its
# own, but two threads that both read the index and then both write it lose one
# job's entry — a checkpointing import thread and another operator's finished
# audit are exactly that pair. Re-entrant because delete and retention call
# helpers that read the index again.
_INDEX_LOCK = threading.RLock()

_JOB_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def is_job_id(value: str) -> bool:
    """Whether `value` is shaped like a job id Warden issues (a lowercase uuid4)."""
    return bool(_JOB_ID.match(value))


class InvalidJobId(ValueError):
    """A job id that is not one Warden could have issued — never a path."""


#: Summary PROGRESS_STATUS of a job whose process ended before the job did.
PROGRESS_INTERRUPTED = "interrupted"

INDEX_FILENAME = "_index.json"

REPORT_CATALOG: dict[str, dict[str, str]] = {
    "results_csv": {
        "suffix": "-results.csv",
        "media_type": "text/csv; charset=utf-8",
        "label": "Results CSV",
    },
    "summary_csv": {
        "suffix": "-summary.csv",
        "media_type": "text/csv; charset=utf-8",
        "label": "Summary CSV",
    },
    "issues_csv": {
        "suffix": "-issues.csv",
        "media_type": "text/csv; charset=utf-8",
        "label": "Issues CSV",
    },
    "student_emails_csv": {
        "suffix": "-student-emails-roster.csv",
        "media_type": "text/csv; charset=utf-8",
        "label": "Student email roster",
    },
    "student_sso_zip": {
        "suffix": "-student-sso-documents.zip",
        "media_type": "application/zip",
        "label": "Student SSO PDFs",
    },
}


def report_route_name(report_key: str) -> str:
    return report_key.removesuffix("_csv") if report_key.endswith("_csv") else report_key


def report_details(report_keys: list[str]) -> dict[str, dict[str, str]]:
    return {
        key: {
            "label": REPORT_CATALOG[key]["label"],
            "media_type": REPORT_CATALOG[key]["media_type"],
        }
        for key in report_keys
        if key in REPORT_CATALOG
    }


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
    licensing: dict[str, Any] | None = None
    #: Outcome of posting this job's student identities to Banner, when the
    #: import asked for it. Shaped like `licensing`: absent when not attempted.
    banner: dict[str, Any] | None = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    document_summary: dict[str, int] = field(default_factory=dict)
    notification_summary: dict[str, int] = field(default_factory=dict)
    #: Who ran this job, and the request that started it (see app.security.identity).
    operator: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = ""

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
            "licensing": self.licensing,
            "banner": self.banner,
            "artifacts": self.artifacts,
            "document_summary": self.document_summary,
            "notification_summary": self.notification_summary,
            "operator": self.operator,
            "correlation_id": self.correlation_id,
            "reports": self.report_paths(),
        }

    def report_paths(self) -> dict[str, str]:
        base = self.job_id
        paths = {
            "results_csv": f"{base}{REPORT_CATALOG['results_csv']['suffix']}",
            "summary_csv": f"{base}{REPORT_CATALOG['summary_csv']['suffix']}",
        }
        if self.issues:
            paths["issues_csv"] = f"{base}{REPORT_CATALOG['issues_csv']['suffix']}"
        if self.run_type in STUDENT_EMAIL_RUN_TYPES and student_email_entries(self.rows, run_type=self.run_type):
            paths["student_emails_csv"] = f"{base}{REPORT_CATALOG['student_emails_csv']['suffix']}"
        if any(artifact.get("kind") == "student_sso_pdf" for artifact in self.artifacts):
            paths["student_sso_zip"] = f"{base}{REPORT_CATALOG['student_sso_zip']['suffix']}"
        return paths


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex}")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(text)
    atomic_replace(tmp, path)


def build_audit_logger(config: dict[str, Any], root: Path) -> "AuditLogger":
    """Construct an AuditLogger with retention pulled from config['reports']."""
    reports = config.get("reports", {}) or {}
    return AuditLogger(
        root / config["paths"]["audit"],
        retention_max_jobs=reports.get("retention_max_jobs"),
        retention_max_age_days=reports.get("retention_max_age_days"),
    )


class AuditLogger:
    def __init__(
        self,
        audit_dir: Path,
        *,
        retention_max_jobs: int | None = None,
        retention_max_age_days: int | None = None,
    ) -> None:
        self.audit_dir = audit_dir
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self.retention_max_jobs = retention_max_jobs
        self.retention_max_age_days = retention_max_age_days

    # ---------- creation ----------

    def create_job(
        self,
        *,
        dry_run: bool,
        source_files: list[str],
        run_type: str = "import",
        target_ou: str = "",
    ) -> ImportJob:
        attribution = attribution_snapshot()
        return ImportJob(
            job_id=str(uuid.uuid4()),
            created_at=datetime.now(timezone.utc).isoformat(),
            dry_run=dry_run,
            run_type=run_type,
            source_files=source_files,
            target_ou=target_ou,
            operator=attribution.get("operator", {}),
            correlation_id=attribution.get("correlation_id", ""),
        )

    # ---------- paths ----------
    #
    # A job id arrives in URLs (/api/jobs/{job_id}/...) and becomes part of a
    # file name, so every path below goes through `_checked`. Starlette decodes
    # %5C to "\" and the route segment matches anything but "/", so on Windows
    # `..\..\x` or `C:\...\x` used to escape data/audit and read any JSON file
    # on the host; and `pilot-identity-reservations` read a non-job file from
    # the folder itself. Every id Warden has ever issued is a uuid4, so nothing
    # else is a job.

    def _checked(self, job_id: str) -> str:
        text = str(job_id or "")
        if not is_job_id(text):
            raise InvalidJobId(text)
        return text

    def _json_path(self, job_id: str) -> Path:
        return self.audit_dir / f"{self._checked(job_id)}.json"

    def _rows_path(self, job_id: str) -> Path:
        return self.audit_dir / f"{self._checked(job_id)}-rows.json.gz"

    def artifact_dir(self, job_id: str) -> Path:
        return self.audit_dir / f"{self._checked(job_id)}-student-sso"

    def artifact_path(self, job_id: str, artifact_id: str) -> Path:
        return self.artifact_dir(job_id) / f"{artifact_id}.pdf"

    def student_sso_zip_path(self, job_id: str) -> Path:
        return self.audit_dir / f"{self._checked(job_id)}-student-sso-documents.zip"

    def _index_path(self) -> Path:
        return self.audit_dir / INDEX_FILENAME

    # ---------- save / load ----------

    def _meta_payload(self, job: ImportJob) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Split a job into a small metadata payload (no rows) and its rows."""
        payload = job.to_payload()
        rows = payload.pop("rows", []) or []
        payload["row_count"] = len(rows)
        payload["issue_count"] = len(payload.get("issues", []) or [])
        payload["rows_external"] = len(rows) > 0
        return payload, rows

    def save_job(self, job: ImportJob) -> dict[str, Path]:
        json_path = self._json_path(job.job_id)
        rows_path = self._rows_path(job.job_id)
        results_csv = self.audit_dir / f"{job.job_id}-results.csv"
        summary_csv = self.audit_dir / f"{job.job_id}-summary.csv"
        issues_csv = self.audit_dir / f"{job.job_id}-issues.csv"

        meta, rows = self._meta_payload(job)
        _atomic_write_text(json_path, json.dumps(meta, indent=2))

        # Rows live in a gzip sidecar so the history list never has to read them.
        if rows:
            tmp = rows_path.with_name(f".{rows_path.name}.tmp-{uuid.uuid4().hex}")
            with gzip.open(tmp, "wt", encoding="utf-8") as handle:
                json.dump(rows, handle)
            atomic_replace(tmp, rows_path)
        elif rows_path.exists():
            rows_path.unlink()

        write_summary_csv(summary_csv, job.to_payload())
        # ad_delete and ad_enable rows are remediation-shaped (action, DN,
        # details), not
        # import-shaped: the import writer has no details column, so the export
        # of a delete job dropped the one field saying what happened to it.
        if job.run_type in {
            "ad_audit",
            "ad_compare",
            "ad_remediate",
            "ad_delete",
            "ad_enable",
            "ad_recycle_audit",
            "ad_recycle_restore",
            "cloud_audit",
            "cloud_remediate",
        }:
            write_ad_audit_results_csv(results_csv, job.rows)
        elif job.run_type in {"license_roster", "license_assign"}:
            write_license_roster_results_csv(results_csv, job.rows)
        elif job.run_type in {"sync_health", "sync_heal"}:
            write_sync_health_results_csv(results_csv, job.rows)
        elif job.run_type == "name_lookup":
            write_name_lookup_results_csv(results_csv, job.rows)
        elif job.run_type == "user_pilot_migration":
            write_pilot_migration_results_csv(results_csv, job.rows)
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

        student_emails_csv = self.audit_dir / f"{job.job_id}-student-emails-roster.csv"
        if job.run_type in STUDENT_EMAIL_RUN_TYPES:
            entries = student_email_entries(job.rows, run_type=job.run_type)
            if entries:
                write_student_emails_csv(student_emails_csv, entries)
                paths["student_emails_csv"] = student_emails_csv
            elif student_emails_csv.exists():
                student_emails_csv.unlink()

        self._upsert_index(self._list_item_from_meta(meta))
        self._enforce_retention()
        return paths

    def save_job_meta(self, job: ImportJob) -> None:
        """Persist job metadata + row sidecar without rewriting CSV exports."""
        json_path = self._json_path(job.job_id)
        rows_path = self._rows_path(job.job_id)
        meta, rows = self._meta_payload(job)
        _atomic_write_text(json_path, json.dumps(meta, indent=2))
        if rows:
            tmp = rows_path.with_name(f".{rows_path.name}.tmp-{uuid.uuid4().hex}")
            with gzip.open(tmp, "wt", encoding="utf-8") as handle:
                json.dump(rows, handle)
            atomic_replace(tmp, rows_path)
        elif rows_path.exists():
            rows_path.unlink()
        self._upsert_index(self._list_item_from_meta(meta))

    def _read_job_payload(self, job_id: str) -> dict[str, Any] | None:
        """The job's JSON, or None — for a malformed id, a missing file, or a
        file that is not that job (it must name itself)."""
        if not is_job_id(str(job_id or "")):
            return None
        json_path = self._json_path(job_id)
        if not json_path.exists():
            return None
        with json_path.open(encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict) or payload.get("job_id") != job_id:
            return None
        return payload

    def load_job_meta(self, job_id: str) -> dict[str, Any] | None:
        return self._read_job_payload(job_id)

    def _load_rows(self, job_id: str) -> list[dict[str, Any]]:
        if not is_job_id(str(job_id or "")):
            return []
        rows_path = self._rows_path(job_id)
        if not rows_path.exists():
            return []
        try:
            with gzip.open(rows_path, "rt", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError):
            return []

    def load_job(self, job_id: str) -> ImportJob | None:
        payload = self._read_job_payload(job_id)
        if payload is None:
            return None
        rows = payload.get("rows") or []
        if not rows and payload.get("rows_external"):
            rows = self._load_rows(job_id)
        return ImportJob(
            job_id=payload["job_id"],
            created_at=payload["created_at"],
            dry_run=payload["dry_run"],
            run_type=payload.get("run_type", "import"),
            source_files=payload.get("source_files", []),
            summary=payload.get("summary", {}),
            rows=rows,
            issues=payload.get("issues", []),
            target_ou=payload.get("target_ou", ""),
            adsync=payload.get("adsync"),
            licensing=payload.get("licensing"),
            banner=payload.get("banner"),
            artifacts=payload.get("artifacts", []),
            document_summary=payload.get("document_summary", {}),
            notification_summary=payload.get("notification_summary", {}),
            operator=payload.get("operator", {}),
            correlation_id=payload.get("correlation_id", ""),
        )

    # ---------- mutation helpers ----------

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
        definition = REPORT_CATALOG.get(report_name)
        if not definition or not is_job_id(str(job_id or "")):
            return None
        path = self.audit_dir / f"{job_id}{definition['suffix']}"
        return path if path.exists() else None

    # ---------- history list (index-backed) ----------

    @staticmethod
    def _list_item_from_meta(payload: dict[str, Any]) -> dict[str, Any]:
        job_id = payload["job_id"]
        row_count = payload.get("row_count")
        if row_count is None:
            row_count = len(payload.get("rows", []) or [])
        issue_count = payload.get("issue_count")
        if issue_count is None:
            issue_count = len(payload.get("issues", []) or [])
        report_keys = list((payload.get("reports") or {}).keys())
        if not report_keys:
            report_keys = ["results_csv", "summary_csv"]
            if issue_count:
                report_keys.append("issues_csv")
        return {
            "job_id": job_id,
            "created_at": payload.get("created_at", ""),
            "run_type": payload.get("run_type", "import"),
            "dry_run": payload.get("dry_run", False),
            "source_files": payload.get("source_files", []),
            "target_ou": payload.get("target_ou", ""),
            "summary": payload.get("summary", {}),
            "row_count": row_count,
            "issue_count": issue_count,
            "operator": (payload.get("operator") or {}).get("user_principal_name", ""),
            "correlation_id": payload.get("correlation_id", ""),
            "report_urls": {
                key: f"/api/jobs/{job_id}/report/{report_route_name(key)}" for key in report_keys
            },
            "report_details": report_details(report_keys),
        }

    def _read_index(self) -> dict[str, dict[str, Any]] | None:
        path = self._index_path()
        if not path.exists():
            return None
        try:
            with path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return None
        jobs = data.get("jobs")
        return jobs if isinstance(jobs, dict) else None

    def _write_index(self, jobs: dict[str, dict[str, Any]]) -> None:
        _atomic_write_text(self._index_path(), json.dumps({"version": 1, "jobs": jobs}))
        # Invalidate the list cache immediately — filesystem mtime resolution can
        # be too coarse to detect rapid successive writes.
        with _LIST_CACHE_LOCK:
            _LIST_CACHE.pop(str(self._index_path()), None)

    def rebuild_index(self) -> dict[str, dict[str, Any]]:
        """Reconstruct the index from job JSON files. Self-healing fallback."""
        with _INDEX_LOCK:
            return self._rebuild_index_locked()

    def _rebuild_index_locked(self) -> dict[str, dict[str, Any]]:
        jobs: dict[str, dict[str, Any]] = {}
        for path in self.audit_dir.glob("*.json"):
            if path.name == INDEX_FILENAME:
                continue
            try:
                with path.open(encoding="utf-8") as handle:
                    payload = json.load(handle)
            except (OSError, json.JSONDecodeError):
                continue
            if not payload.get("job_id"):
                continue
            jobs[payload["job_id"]] = self._list_item_from_meta(payload)
        self._write_index(jobs)
        return jobs

    def _upsert_index(self, item: dict[str, Any]) -> None:
        with _INDEX_LOCK:
            jobs = self._read_index()
            if jobs is None:
                jobs = self.rebuild_index()
            jobs[item["job_id"]] = item
            self._write_index(jobs)

    def _close_interrupted_licensing(self, job: ImportJob) -> None:
        message = (
            "The server stopped while M365 licenses were being assigned for this import. "
            "Run Assign M365 licenses again: accounts already licensed read as ALREADY_ASSIGNED, "
            "so a second pass only does what the first did not."
        )
        job.summary = {k: v for k, v in (job.summary or {}).items() if not k.startswith("PROGRESS_")}
        job.licensing = {**(job.licensing or {}), "status": PROGRESS_INTERRUPTED, "message": message}
        job.issues.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "code": "LICENSING_INTERRUPTED",
                "message": message,
            }
        )
        self.save_job(job)

    def running_job_ids(self) -> list[str]:
        return [
            str(item.get("job_id") or "")
            for item in self._sorted_items()
            if str((item.get("summary") or {}).get("PROGRESS_STATUS") or "") == "running"
        ]

    def mark_interrupted_jobs(self) -> list[str]:
        """Close out every job a previous process left marked as running.

        Background work runs on threads inside the server process, so when the
        process ends — a restart, an update, a crash — that work ends with it,
        and nothing used to say so: the job read "running" forever, its badge
        never cleared, polling browsers waited on it, and delete refused it with
        409. Call this once at startup, before anything new can start; at that
        moment nothing can legitimately be running. What the job wrote before it
        stopped stays in its rows: those writes happened.
        """
        closed: list[str] = []
        for job_id in self.running_job_ids():
            job = self.load_job(job_id)
            if job is None:
                continue
            if (job.summary or {}).get("PROGRESS_PHASE") == "licensing":
                # The import itself finished; only the licence pass after it
                # was cut off. Say that, and leave the job's own result alone.
                self._close_interrupted_licensing(job)
                closed.append(job_id)
                continue
            done = len(job.rows)
            total = int((job.summary or {}).get("PROGRESS_TOTAL") or 0)
            counts: dict[str, int] = {}
            for row in job.rows:
                status = str(row.get("status") or "UNKNOWN")
                counts[status] = counts.get(status, 0) + 1
            job.summary = {
                **counts,
                "PROGRESS_STATUS": PROGRESS_INTERRUPTED,
                "PROGRESS_DONE": done,
                "PROGRESS_TOTAL": total,
            }
            job.issues.append(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "code": "JOB_INTERRUPTED",
                    "message": (
                        f"The server stopped while this job was running, after {done}"
                        + (f" of {total}" if total else "")
                        + " row(s). The rows above were processed; the rest were not. "
                        "Re-run the preview before running the remainder."
                    ),
                }
            )
            self.save_job(job)
            closed.append(job_id)
        return closed

    def index_mtime(self) -> float:
        try:
            return self._index_path().stat().st_mtime
        except FileNotFoundError:
            return 0.0

    def _sorted_items(self) -> list[dict[str, Any]]:
        path = str(self._index_path())
        try:
            mtime: float | None = self._index_path().stat().st_mtime
        except FileNotFoundError:
            mtime = None

        with _LIST_CACHE_LOCK:
            cached = _LIST_CACHE.get(path)
            if cached and mtime is not None and cached[0] == mtime:
                return cached[1]

        jobs = self._read_index()
        if jobs is None:
            jobs = self.rebuild_index()
            try:
                mtime = self._index_path().stat().st_mtime
            except FileNotFoundError:
                mtime = None

        items = sorted(jobs.values(), key=lambda item: item.get("created_at", ""), reverse=True)
        with _LIST_CACHE_LOCK:
            _LIST_CACHE[path] = (mtime, items)
        return items

    def list_jobs(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        items = self._sorted_items()
        start = max(0, offset)
        if limit <= 0:
            return items[start:]
        return items[start : start + limit]

    def job_count(self) -> int:
        return len(self._sorted_items())

    def query_jobs(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        run_type: str = "",
        mode: str = "",
        q: str = "",
        exclude_run_types: set[str] | frozenset[str] = frozenset(),
    ) -> tuple[list[dict[str, Any]], int]:
        """One page of the filtered job index, plus how many jobs matched.

        The Jobs workspace used to download the whole index and filter it in the
        browser, so a narrowed view still paid for every retained job.
        """
        from app.audit.job_rows import filter_job_index

        items = filter_job_index(
            self._sorted_items(),
            run_type=run_type,
            mode=mode,
            q=q,
            exclude_run_types=exclude_run_types,
        )
        start = max(0, offset)
        page = items[start:] if limit <= 0 else items[start : start + limit]
        return page, len(items)

    #: Job types whose rows record an account being issued from a source row,
    #: so a FINAID on them is the export's address for that person.
    PERSONAL_ADDRESS_RUN_TYPES = frozenset({"import", "user_create"})
    #: Row outcomes where the row's campus ID and the account are known to be
    #: the same person: the account was written for that row. A NEEDS_REVIEW or
    #: SKIPPED import row is the opposite case — it is about a *collision*, and
    #: carries one person's FINAID next to another person's derived address.
    PERSONAL_ADDRESS_ROW_STATUSES = frozenset({"CREATED", "UPDATED", "LINKED", "FILLED", "MIGRATED"})

    @staticmethod
    def campus_id_key(value: Any) -> str:
        return str(value or "").strip().casefold()

    def find_personal_addresses(
        self, keys: set[str] | None = None, *, max_jobs: int = 200
    ) -> dict[str, dict[str, Any]]:
        """Recover the personal address a source export gave for each campus ID.

        Active Directory has no personal-address attribute, so `FINAID` exists in
        exactly one place after an import: the job row that created the account.
        That is why "the personal address on file" was offered on the Jobs screen
        and nowhere else — the account card had no way to know one.

        **Keyed by campus ID and nothing else.** It used to match any row sharing
        a username, mail, UPN or DN with the account, from any job, in any status
        — and a collided import row for a *new* John Smith carries the existing
        `john.smith@` next to the new person's personal email, so re-sending the
        existing John Smith his handout mailed it to a stranger. A username or
        address can pass to another person; the campus ID is the dedup key and
        does not. Only live import / manual-create rows that wrote the account
        count (`PERSONAL_ADDRESS_ROW_STATUSES`), never dry runs, and never an
        SSO dispatch job's own copy of an address.

        Jobs are read newest-first, so the newest record wins; the return maps
        each casefolded campus ID to `{finaid, work1, job_id, created_at}`.
        `keys` (campus IDs) narrows the scan and lets it stop early.

        A recovered address is a record of what the export said at import time.
        It is not authoritative and can be stale, which is why the interface
        names the job it came from rather than presenting it as a fact.
        """
        wanted = {self.campus_id_key(key) for key in (keys or set())} - {""}
        if keys is not None and not wanted:
            return {}

        found: dict[str, dict[str, Any]] = {}
        for item in self._sorted_items()[:max_jobs]:
            job_id = str(item.get("job_id") or "")
            if not job_id or item.get("dry_run"):
                continue
            if str(item.get("run_type") or "") not in self.PERSONAL_ADDRESS_RUN_TYPES:
                continue
            for row in self._load_rows(job_id):
                if str(row.get("status") or "") not in self.PERSONAL_ADDRESS_ROW_STATUSES:
                    continue
                finaid = str(row.get("finaid") or "").strip()
                work1 = str(row.get("work1") or "").strip()
                if not finaid and not work1:
                    continue
                campus_id = self.campus_id_key(row.get("extension_attribute3") or row.get("student_id"))
                if not campus_id or campus_id in found or (wanted and campus_id not in wanted):
                    continue
                found[campus_id] = {
                    "finaid": finaid,
                    "work1": work1,
                    "job_id": job_id,
                    "created_at": str(item.get("created_at") or ""),
                }
            if wanted and set(found) >= wanted:
                break
        return found

    def query_rows(
        self,
        job_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        status: str = "",
        q: str = "",
        sort: str = "",
        order: str = "asc",
    ) -> dict[str, Any] | None:
        from app.audit.job_rows import query_job_rows

        job = self.load_job(job_id)
        if job is None:
            return None
        payload = query_job_rows(
            job.rows,
            offset=offset,
            limit=limit,
            status=status,
            q=q,
            sort=sort,
            order=order,
        )
        payload["job_id"] = job_id
        payload["run_type"] = job.run_type
        payload["dry_run"] = job.dry_run
        return payload

    def export_rows_csv(
        self,
        job_id: str,
        *,
        status: str = "",
        q: str = "",
        sort: str = "",
        order: str = "asc",
        columns: list[str] | None = None,
    ) -> str | None:
        from app.audit.job_rows import filter_job_rows, rows_to_csv, sort_job_rows

        job = self.load_job(job_id)
        if job is None:
            return None
        filtered = filter_job_rows(job.rows, status=status, q=q)
        sorted_rows = sort_job_rows(filtered, sort=sort, order=order)
        return rows_to_csv(sorted_rows, columns=columns)

    def export_index_csv(self, *, run_type: str = "", mode: str = "", q: str = "") -> str:
        """CSV of the job index (one line per retained job), with list-style filters."""
        from app.audit.job_rows import filter_job_index, job_index_to_csv

        items = filter_job_index(self._sorted_items(), run_type=run_type, mode=mode, q=q)
        return job_index_to_csv(items)

    # ---------- deletion / retention ----------

    def delete_job(self, job_id: str) -> bool:
        """Delete one job's files + index entry.

        Only removes the known per-job files inside the audit directory; the
        job must exist in the index (rebuilt if missing) so arbitrary paths can
        never be deleted.
        """
        if not is_job_id(str(job_id or "")):
            return False
        with _INDEX_LOCK:
            jobs = self._read_index()
            if jobs is None:
                jobs = self.rebuild_index()
            if job_id not in jobs:
                return False
            self._delete_job_files(job_id)
            jobs.pop(job_id, None)
            self._write_index(jobs)
        return True

    def _delete_job_files(self, job_id: str) -> None:
        for suffix in (
            ".json",
            "-rows.json.gz",
            "-results.csv",
            "-summary.csv",
            "-issues.csv",
            "-student-emails-roster.csv",
            "-student-sso-documents.zip",
        ):
            candidate = self.audit_dir / f"{job_id}{suffix}"
            if candidate.exists():
                try:
                    candidate.unlink()
                except OSError:
                    pass
        artifact_dir = self.artifact_dir(job_id)
        if artifact_dir.exists():
            try:
                shutil.rmtree(artifact_dir)
            except OSError:
                pass

    def _enforce_retention(self) -> None:
        if not self.retention_max_jobs and not self.retention_max_age_days:
            return
        with _INDEX_LOCK:
            self._enforce_retention_locked()

    def _enforce_retention_locked(self) -> None:
        jobs = self._read_index()
        if jobs is None:
            return
        items = sorted(jobs.values(), key=lambda item: item.get("created_at", ""), reverse=True)

        doomed: list[str] = []
        if self.retention_max_jobs and len(items) > self.retention_max_jobs:
            for item in items[self.retention_max_jobs:]:
                doomed.append(item["job_id"])

        if self.retention_max_age_days:
            cutoff = datetime.now(timezone.utc).timestamp() - self.retention_max_age_days * 86400
            for item in items:
                created = item.get("created_at", "")
                try:
                    ts = datetime.fromisoformat(created).timestamp()
                except ValueError:
                    continue
                if ts < cutoff and item["job_id"] not in doomed:
                    doomed.append(item["job_id"])

        # Never a job that is still being written: its thread would recreate
        # the files a moment later, minus the index entry.
        running = {
            job_id
            for job_id, item in jobs.items()
            if str((item.get("summary") or {}).get("PROGRESS_STATUS") or "") == "running"
        }
        doomed = [job_id for job_id in doomed if job_id not in running]
        if not doomed:
            return
        for job_id in doomed:
            self._delete_job_files(job_id)
            jobs.pop(job_id, None)
        self._write_index(jobs)
