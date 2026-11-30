from __future__ import annotations

import logging
import threading
import time
from typing import Any

from app.ad.deleted_search import DeletedUserSearch
from app.ad.powershell import normalize_guid
from app.ad.recycle_bin import RecycleBinError, read_recycle_bin_status, restore_ad_object
from app.audit.logger import ImportJob
from app.services.base import ConfigBackedService
from app.transform.recycle_analyze import analyze_deleted_ad_users

logger = logging.getLogger("warden.recycle")

_STATUS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_STATUS_LOCK = threading.Lock()
_RECYCLE_AUDIT_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_RECYCLE_AUDIT_LOCK = threading.Lock()
_ACTIVE_JOB_ID: str | None = None
_RESTORE_LOCK = threading.Lock()


def clear_recycle_status_cache() -> None:
    with _STATUS_LOCK:
        _STATUS_CACHE.clear()


def clear_recycle_audit_cache() -> None:
    with _RECYCLE_AUDIT_LOCK:
        _RECYCLE_AUDIT_CACHE.clear()


class AdRecycleService(ConfigBackedService):
    def configure(self) -> None:
        audit_cfg = self.config.get("ad_audit", {}) or {}
        self.audit_cfg = audit_cfg
        self.recycle_cfg = audit_cfg.get("recycle_bin", {}) or {}
        self.adsync_cfg = self.config.get("adsync", {}) or {}
        self.ad_cfg = self.config.get("ad", {}) or {}

    def _recycle_enabled(self) -> bool:
        return bool(self.recycle_cfg.get("enabled", True))

    def _restore_enabled(self) -> bool:
        return bool(self.recycle_cfg.get("restore_enabled", True))

    def _search_max(self) -> int:
        return max(1, min(int(self.recycle_cfg.get("search_max", 25)), 200))

    def _audit_max_rows(self) -> int:
        return max(1, min(int(self.recycle_cfg.get("audit_max_rows", 5000)), 50000))

    def _scan_deleted_cached(self, ttl: int, max_rows: int) -> list[dict[str, Any]]:
        key = (self.ad_cfg.get("base_dn") or "default").strip().lower()
        now = time.monotonic()
        if ttl > 0:
            with _RECYCLE_AUDIT_LOCK:
                hit = _RECYCLE_AUDIT_CACHE.get(key)
                if hit and hit[0] > now:
                    return hit[1]
        with self._ad_client() as client:
            raw_rows = DeletedUserSearch(client).scan_all_deleted_users(limit=max_rows)
        if ttl > 0:
            with _RECYCLE_AUDIT_LOCK:
                _RECYCLE_AUDIT_CACHE[key] = (now + ttl, raw_rows)
        return raw_rows

    def _bind_credentials(self) -> tuple[str, str]:
        settings = self.settings
        user = (settings.ad_sync_user or settings.ad_bind_user or "").strip()
        password = settings.ad_sync_password or settings.ad_bind_password or ""
        return user, password

    def _restore_server(self) -> str:
        server = str(self.recycle_cfg.get("ad_server") or "").strip()
        if not server:
            servers = self.ad_cfg.get("servers") or []
            if servers:
                server = str(servers[0].get("host") or "").strip()
        return server

    def active_job_id(self) -> str | None:
        return _ACTIVE_JOB_ID

    def get_recycle_bin_status(self, *, refresh: bool = False) -> dict[str, Any]:
        self.reload_config()
        ttl = 0 if refresh else int(self.audit_cfg.get("scan_cache_seconds", 600))
        key = (self.ad_cfg.get("base_dn") or "default").strip().lower()
        now = time.monotonic()
        if ttl > 0:
            with _STATUS_LOCK:
                hit = _STATUS_CACHE.get(key)
                if hit and hit[0] > now:
                    return hit[1]

        ldap_status: dict[str, Any] = {}
        ps_status: dict[str, Any] = {}
        issues: list[dict[str, str]] = []

        with self._ad_client() as client:
            try:
                ldap_status = DeletedUserSearch(client).probe_recycle_bin_enabled()
            except Exception as exc:
                issues.append({"code": "RECYCLE_LDAP_STATUS_FAILED", "message": str(exc)})

        bind_user, bind_password = self._bind_credentials()
        try:
            ps_status = read_recycle_bin_status(
                recycle_config=self.recycle_cfg,
                bind_user=bind_user,
                bind_password=bind_password,
                adsync_config=self.adsync_cfg,
                ad_config=self.ad_cfg,
            )
        except RecycleBinError as exc:
            issues.append({"code": "RECYCLE_PS_STATUS_FAILED", "message": str(exc)})

        enabled = bool(ldap_status.get("enabled")) or bool(ps_status.get("enabled"))
        payload = {
            "enabled": enabled,
            "ldap": ldap_status,
            "powershell": ps_status,
            "restore_enabled": self._restore_enabled(),
            "search_enabled": self._recycle_enabled(),
            "search_max": self._search_max(),
            "issues": issues,
            "message": ps_status.get("message") or ldap_status.get("message") or "",
        }
        if ttl > 0:
            with _STATUS_LOCK:
                _STATUS_CACHE[key] = (now + ttl, payload)
        return payload

    def search_deleted(
        self,
        query: str,
        *,
        mode: str = "query",
    ) -> ImportJob:
        self.reload_config()
        if not self._recycle_enabled():
            raise ValueError(
                "AD Recycle Bin search is disabled in config.yaml (ad_audit.recycle_bin.enabled)."
            )

        limit = self._search_max()
        text = (query or "").strip()
        list_all = not text
        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="ad_recycle_search",
            target_ou="AD Recycle Bin",
        )

        total_deleted: int | None = None
        if list_all:
            ttl = int(self.audit_cfg.get("scan_cache_seconds", 600))
            all_rows = self._scan_deleted_cached(ttl, self._audit_max_rows())
            total_deleted = len(all_rows)
            raw_rows = DeletedUserSearch.sort_rows_by_when_changed(all_rows)[:limit]
        else:
            with self._ad_client() as client:
                raw_rows = DeletedUserSearch(client).search_deleted_users(
                    query, mode=mode, limit=limit
                )

        findings, summary = analyze_deleted_ad_users(raw_rows)
        job.rows = findings
        job.summary = {
            **summary,
            "QUERY": text,
            "MODE": (mode or "query").strip().lower(),
            "RESULT_COUNT": len(findings),
            "SEARCH_MAX": limit,
        }
        if list_all:
            job.summary["LIST_ALL"] = True
            job.summary["TOTAL_DELETED"] = total_deleted or 0
            if (total_deleted or 0) > len(findings):
                job.summary["LIST_CAPPED"] = True
        self.audit.save_job(job)
        return job

    def run_recycle_audit(self, *, refresh: bool = False) -> ImportJob:
        self.reload_config()
        if not self._recycle_enabled():
            raise ValueError(
                "AD Recycle Bin is disabled in config.yaml (ad_audit.recycle_bin.enabled)."
            )

        max_rows = self._audit_max_rows()
        ttl = 0 if refresh else int(self.audit_cfg.get("scan_cache_seconds", 600))
        job = self.audit.create_job(
            dry_run=False,
            source_files=[],
            run_type="ad_recycle_audit",
            target_ou="AD Recycle Bin",
        )

        raw_rows = self._scan_deleted_cached(ttl, max_rows)
        findings, summary = analyze_deleted_ad_users(raw_rows)
        summary["USERS_SCANNED"] = len(raw_rows)
        summary["AUDIT_MAX_ROWS"] = max_rows
        job.rows = findings
        job.summary = summary

        note = "fresh LDAP pull (cache bypassed)" if refresh else "deleted-object list may use cache"
        job.issues = [
            {
                "code": "AD_RECYCLE_AUDIT_COMPLETE",
                "message": (
                    f"Scanned {len(raw_rows)} deleted AD user object(s) in the Recycle Bin; {note}."
                ),
            },
        ]
        if len(raw_rows) >= max_rows:
            job.issues.append(
                {
                    "code": "AD_RECYCLE_AUDIT_CAPPED",
                    "message": (
                        f"Scan stopped at audit_max_rows ({max_rows}). "
                        "Raise ad_audit.recycle_bin.audit_max_rows or search by ID in Users."
                    ),
                }
            )
        self.audit.save_job(job)
        return job

    def _entra_precheck(self, row: dict[str, Any]) -> list[str]:
        messages: list[str] = []
        client = self._graph_client(required=False)
        if client is None:
            return messages

        upn = str(row.get("user_principal_name") or "").strip()
        mail = str(row.get("mail") or "").strip()
        if not upn and not mail:
            return messages

        try:
            active = client.get_user_by_identity(upn=upn, mail=mail)
            if active:
                messages.append(
                    f"Entra still has an active account for {upn or mail} — restoring on-prem may "
                    "recreate a duplicate on the next sync cycle."
                )
            deleted = client.find_deleted_users(upn=upn, mail=mail)
            if deleted:
                messages.append(
                    f"Entra has {len(deleted)} soft-deleted account(s) with the same address — "
                    "restore on-prem first, then restore in Entra if needed."
                )
        except Exception as exc:
            messages.append(f"Entra pre-restore check failed: {exc}")
        return messages

    def _status_counts(self, job: ImportJob) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in job.rows:
            status = str(row.get("status", "UNKNOWN"))
            counts[status] = counts.get(status, 0) + 1
        return counts

    def _save_progress(self, job: ImportJob) -> None:
        counts = self._status_counts(job)
        total = int(job.summary.get("PROGRESS_TOTAL", len(job.rows)) or 0)
        job.summary = {
            "PROGRESS_STATUS": "running",
            "PROGRESS_DONE": len(job.rows),
            "PROGRESS_TOTAL": total,
            **counts,
        }
        self.audit.save_job_meta(job)

    def _mark_failed(self, job: ImportJob, message: str) -> None:
        counts = self._status_counts(job)
        total = int(job.summary.get("PROGRESS_TOTAL", len(job.rows)) or 0)
        job.summary = {
            "PROGRESS_STATUS": "failed",
            "PROGRESS_DONE": len(job.rows),
            "PROGRESS_TOTAL": total,
            **counts,
        }
        job.issues.append({"code": "AD_RECYCLE_RESTORE_FAILED", "message": message})
        self.audit.save_job(job)

    def start_background_restore(self, accounts: list[dict[str, Any]], *, dry_run: bool) -> ImportJob:
        global _ACTIVE_JOB_ID
        self.reload_config()
        if not self._restore_enabled():
            raise ValueError(
                "AD Recycle Bin restore is disabled in config.yaml (ad_audit.recycle_bin.restore_enabled)."
            )
        if not accounts:
            raise ValueError("Select at least one deleted AD account to restore.")

        with _RESTORE_LOCK:
            if _ACTIVE_JOB_ID:
                raise ValueError(
                    f"AD recycle restore already running (job {_ACTIVE_JOB_ID}). "
                    "Wait for it to finish or check Jobs."
                )
            job = self.audit.create_job(
                dry_run=dry_run,
                source_files=[],
                run_type="ad_recycle_restore",
                target_ou="AD Recycle Bin",
            )
            job.summary = {
                "PROGRESS_STATUS": "running",
                "PROGRESS_DONE": 0,
                "PROGRESS_TOTAL": len(accounts),
            }
            _ACTIVE_JOB_ID = job.job_id

        self.audit.save_job_meta(job)
        logger.info(
            "AD recycle restore queued job=%s dry_run=%s accounts=%d",
            job.job_id,
            dry_run,
            len(accounts),
        )
        thread = threading.Thread(
            target=self._run_background_restore,
            args=(job.job_id, accounts, dry_run),
            name=f"ad-recycle-restore-{job.job_id[:8]}",
            daemon=True,
        )
        thread.start()
        return job

    def _run_background_restore(
        self,
        job_id: str,
        accounts: list[dict[str, Any]],
        dry_run: bool,
    ) -> None:
        global _ACTIVE_JOB_ID
        try:
            self.reload_config()
            job = self.audit.load_job(job_id)
            if job is None:
                raise RuntimeError(f"Job {job_id} not found")
            self._restore_accounts(job, accounts, dry_run=dry_run)
            counts = self._status_counts(job)
            job.summary = {
                "PROGRESS_STATUS": "completed",
                "PROGRESS_DONE": len(job.rows),
                "PROGRESS_TOTAL": len(accounts),
                **counts,
                "TOTAL": len(job.rows),
            }
            self.audit.save_job(job)
        except Exception as exc:
            logger.exception("AD recycle restore job %s failed", job_id)
            job = self.audit.load_job(job_id)
            if job is not None:
                self._mark_failed(job, str(exc))
        finally:
            with _RESTORE_LOCK:
                if _ACTIVE_JOB_ID == job_id:
                    _ACTIVE_JOB_ID = None

    def restore_accounts(self, accounts: list[dict[str, Any]], *, dry_run: bool) -> ImportJob:
        self.reload_config()
        if not self._restore_enabled():
            raise ValueError(
                "AD Recycle Bin restore is disabled in config.yaml (ad_audit.recycle_bin.restore_enabled)."
            )
        if not accounts:
            raise ValueError("Select at least one deleted AD account to restore.")

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="ad_recycle_restore",
            target_ou="AD Recycle Bin",
        )
        self._restore_accounts(job, accounts, dry_run=dry_run)
        counts = self._status_counts(job)
        job.summary = {
            **counts,
            "TOTAL": len(job.rows),
        }
        self.audit.save_job(job)
        return job

    def _restore_accounts(
        self,
        job: ImportJob,
        accounts: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> None:
        bind_user, bind_password = self._bind_credentials()
        server = self._restore_server()

        for item in accounts:
            guid = str(item.get("object_guid") or item.get("objectGUID") or "").strip()
            dn = str(item.get("distinguished_name") or item.get("distinguishedName") or "").strip()
            row = {
                "object_guid": guid,
                "distinguished_name": dn,
                "display_name": item.get("display_name") or item.get("displayName") or "",
                "mail": item.get("mail") or "",
                "user_principal_name": item.get("user_principal_name") or item.get("userPrincipalName") or "",
                "extension_attribute3": item.get("extension_attribute3") or item.get("extensionAttribute3") or "",
                "last_known_parent": item.get("last_known_parent") or item.get("lastKnownParent") or "",
            }

            if guid:
                try:
                    guid = normalize_guid(guid)
                except ValueError:
                    guid = ""
                    row["status"] = "FAILED"
                    row["details"] = f"object_guid {row['object_guid']!r} is not a GUID"
                    row["messages"] = [row["details"]]
                    job.rows.append(row)
                    self._save_progress(job)
                    continue
            if not guid:
                row["status"] = "FAILED"
                row["details"] = "object_guid is required"
                row["messages"] = [row["details"]]
                job.rows.append(row)
                self._save_progress(job)
                continue

            precheck = self._entra_precheck(row)
            try:
                if dry_run:
                    detail = "Would restore deleted AD object to its last known parent"
                    if row.get("last_known_parent"):
                        detail += f" ({row['last_known_parent']})"
                    row["status"] = "DRY_RESTORE"
                    row["details"] = detail
                    row["messages"] = [detail, *precheck]
                else:
                    restore_ad_object(
                        guid,
                        recycle_config=self.recycle_cfg,
                        bind_user=bind_user,
                        bind_password=bind_password,
                        adsync_config=self.adsync_cfg,
                        ad_config=self.ad_cfg,
                        server=server,
                    )
                    detail = "Account restored from the AD Recycle Bin"
                    if row.get("last_known_parent"):
                        detail += f" to {row['last_known_parent']}"
                    row["status"] = "RESTORED"
                    row["details"] = detail
                    row["messages"] = [detail, *precheck]
            except RecycleBinError as exc:
                row["status"] = "FAILED"
                row["details"] = str(exc)
                row["messages"] = [str(exc), *precheck]

            job.rows.append(row)
            self._save_progress(job)
