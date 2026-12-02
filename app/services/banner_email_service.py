from __future__ import annotations

import uuid
from typing import Any, Iterable

from app.audit.logger import ImportJob, build_audit_logger
from app.audit.student_emails import STUDENT_EMAIL_RUN_TYPES, student_email_entries
from app.banner.client import BannerEmailApiClient, BannerEmailApiConfig, BannerEmailApiError
from app.banner.models import normalize_update
from app.banner.oracle import BannerOracleClient, BannerOracleConfig, BannerOracleError
from app.config import get_settings, load_yaml_config, project_root

MAX_BATCH_ROWS = 500


def allowed_student_email_domains(config: dict[str, Any]) -> set[str]:
    domains: set[str] = set()
    configured = config.get("domains", {}) or {}
    student_domain = str(configured.get("student") or "").strip().lstrip("@").lower()
    if student_domain:
        domains.add(student_domain)

    pilot = config.get("student_identity_pilot", {}) or {}
    pilot_domain = str(pilot.get("domain") or "").strip().lstrip("@").lower()
    if pilot_domain:
        domains.add(pilot_domain)
    return domains


#: GOREMAL codes read for a student's personal address, best first.
DEFAULT_PERSONAL_EMAIL_CODES = ("HOM1", "HOM2")


class BannerEmailService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())
        self.allowed_domains = allowed_student_email_domains(self.config)

    def _oracle_configured(self) -> bool:
        return all(
            str(value or "").strip()
            for value in (
                self.settings.banner_db_dsn,
                self.settings.banner_db_user,
                self.settings.banner_db_password,
                self.settings.banner_db_email_code,
            )
        )

    def _ords_configured(self) -> bool:
        return all(
            str(value or "").strip()
            for value in (
                self.settings.banner_email_api_url,
                self.settings.banner_email_token_url,
                self.settings.banner_email_client_id,
                self.settings.banner_email_client_secret,
                self.settings.banner_email_type_code,
            )
        )

    def backend(self) -> str:
        # Direct Oracle wins when both are filled in: it is the path the DBA
        # granted us, and an install that has it has no reason to prefer an ORDS
        # endpoint that may still be the fail-closed stub.
        if self._oracle_configured():
            return "oracle"
        if self._ords_configured():
            return "ords"
        return "unconfigured"

    def _oracle_config(self) -> BannerOracleConfig:
        required = {
            "BANNER_DB_DSN": self.settings.banner_db_dsn,
            "BANNER_DB_USER": self.settings.banner_db_user,
            "BANNER_DB_PASSWORD": self.settings.banner_db_password,
            "BANNER_DB_EMAIL_CODE": self.settings.banner_db_email_code,
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            raise ValueError(
                "Banner Oracle access is not configured. Set "
                + ", ".join(missing)
                + " in .env."
            )
        return BannerOracleConfig(
            dsn=self.settings.banner_db_dsn.strip(),
            user=self.settings.banner_db_user.strip(),
            password=self.settings.banner_db_password,
            email_type_code=self.settings.banner_db_email_code.strip().upper(),
            preferred_ind=(self.settings.banner_db_preferred_ind or "N").strip().upper()[:1] or "N",
            disp_web_ind=(self.settings.banner_db_disp_web_ind or "N").strip().upper()[:1] or "N",
            data_origin=self.settings.banner_db_data_origin.strip() or "Banner",
            deactivate_other_rows=bool(self.settings.banner_db_deactivate_other_rows),
            ucid_table=self.settings.banner_db_ucid_table.strip() or "GOBUMAP",
            ucid_column=self.settings.banner_db_ucid_column.strip() or "GOBUMAP_UDC_ID",
            ucid_pidm_column=self.settings.banner_db_ucid_pidm_column.strip() or "GOBUMAP_PIDM",
        )

    def _api_config(self) -> BannerEmailApiConfig:
        required = {
            "BANNER_EMAIL_API_URL": self.settings.banner_email_api_url,
            "BANNER_EMAIL_TOKEN_URL": self.settings.banner_email_token_url,
            "BANNER_EMAIL_CLIENT_ID": self.settings.banner_email_client_id,
            "BANNER_EMAIL_CLIENT_SECRET": self.settings.banner_email_client_secret,
            "BANNER_EMAIL_TYPE_CODE": self.settings.banner_email_type_code,
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            raise ValueError("Banner email API is not configured. Set " + ", ".join(missing) + " in .env.")
        return BannerEmailApiConfig(
            endpoint_url=self.settings.banner_email_api_url.strip(),
            token_url=self.settings.banner_email_token_url.strip(),
            client_id=self.settings.banner_email_client_id.strip(),
            client_secret=self.settings.banner_email_client_secret,
            email_type_code=self.settings.banner_email_type_code.strip().upper(),
            timeout_seconds=float(self.settings.banner_email_timeout_seconds),
            verify_tls=bool(self.settings.banner_email_verify_tls),
        )

    def build_client(self):
        backend = self.backend()
        if backend == "oracle":
            return BannerOracleClient(self._oracle_config())
        if backend == "ords":
            return BannerEmailApiClient(self._api_config())
        raise ValueError(
            "Banner is not configured. Set BANNER_DB_DSN, BANNER_DB_USER, "
            "BANNER_DB_PASSWORD and BANNER_DB_EMAIL_CODE in .env to post student "
            "IDs directly to Banner."
        )

    def configuration_status(self) -> dict[str, Any]:
        backend = self.backend()
        status: dict[str, Any] = {
            "backend": backend,
            "configured": backend != "unconfigured",
            "allowed_domains": sorted(self.allowed_domains),
            "max_batch_rows": MAX_BATCH_ROWS,
        }
        if backend == "oracle":
            # Never the user or password — this endpoint is readable by anyone
            # with server.view, and the DSN alone is enough to confirm the target.
            status.update(
                dsn=self.settings.banner_db_dsn,
                email_type_code=self.settings.banner_db_email_code,
                preferred_ind=self.settings.banner_db_preferred_ind,
                data_origin=self.settings.banner_db_data_origin,
                deactivate_other_rows=bool(self.settings.banner_db_deactivate_other_rows),
            )
        else:
            status.update(
                endpoint_url=self.settings.banner_email_api_url,
                token_url=self.settings.banner_email_token_url,
                email_type_code=self.settings.banner_email_type_code,
                verify_tls=bool(self.settings.banner_email_verify_tls),
            )
        return status

    @staticmethod
    def _row_value(payload: dict[str, Any], *names: str, default: Any = "") -> Any:
        lowered = {str(key).lower(): value for key, value in payload.items()}
        for name in names:
            if name.lower() in lowered:
                return lowered[name.lower()]
        return default

    @staticmethod
    def _as_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        return str(value or "").strip().lower() in {"1", "true", "yes", "y"}

    def lookup_ucids(self, student_ids: Iterable[str]) -> dict[str, str]:
        """Campus ID -> UCID from Banner. Read-only; requires the direct path.

        The ORDS backend has no equivalent — it exposes one email endpoint, not
        the database — so this is refused rather than silently answering empty,
        which would read as "Banner has no UCIDs".
        """
        if self.backend() != "oracle":
            raise ValueError(
                "Reading UCIDs needs the direct Banner connection (BANNER_DB_* in .env)."
            )
        return BannerOracleClient(self._oracle_config()).fetch_ucids(student_ids)

    def personal_email_codes(self) -> list[str]:
        """`banner.personal_email_codes`, in precedence order (HOM1, then HOM2, by default)."""
        raw = (self.config.get("banner", {}) or {}).get("personal_email_codes")
        if raw is None:
            raw = list(DEFAULT_PERSONAL_EMAIL_CODES)
        if isinstance(raw, str):
            raw = [part for part in raw.replace(";", ",").split(",")]
        return [str(code).strip().upper() for code in raw if str(code or "").strip()]

    def lookup_personal_emails(self, student_ids: Iterable[str]) -> dict[str, list[tuple[str, str]]]:
        """Campus ID (upper) -> [(code, address)] from GOREMAL, best first. Read-only; direct path only.

        Refused rather than answered empty on the ORDS backend, for the same
        reason as `lookup_ucids`: an empty answer would read as "no personal
        address in Banner".
        """
        if self.backend() != "oracle":
            raise ValueError(
                "Reading personal addresses needs the direct Banner connection (BANNER_DB_* in .env)."
            )
        return BannerOracleClient(self._oracle_config()).fetch_personal_emails(
            student_ids, self.personal_email_codes()
        )

    def post_for_job(self, job: ImportJob) -> dict[str, Any]:
        """Post the identities a completed job just gave students.

        Called at the end of a live import so the accounts it created reach
        Banner without anyone re-finding them in a report. Every reason not to
        act returns `skipped` with a stated reason rather than raising: this
        runs after the import has already succeeded, and a Banner problem must
        not turn a good import into a failed request.

        The rows come from `student_email_entries`, the same classification the
        Jobs and roster paths use, so what fires automatically here and what an
        operator posts by hand are the same set.
        """
        if job.dry_run:
            return {"status": "skipped", "reason": "The import was a dry run."}
        if job.run_type not in STUDENT_EMAIL_RUN_TYPES:
            return {"status": "skipped", "reason": f"A {job.run_type} job sets no campus identity."}
        if self.backend() == "unconfigured":
            return {"status": "skipped", "reason": "Banner is not configured on this install."}

        entries = student_email_entries(job.rows, run_type=job.run_type)
        if not entries:
            return {"status": "skipped", "reason": "The import created no student identities."}

        rows = [
            {"student_id": number, "email_address": email}
            for number, email in entries[:MAX_BATCH_ROWS]
        ]
        overflow = len(entries) - len(rows)

        try:
            banner_job = self.update_student_emails(rows, dry_run=False)
        except Exception as exc:  # noqa: BLE001 - the import already succeeded
            return {"status": "failed", "message": str(exc), "requested": len(rows)}

        counts: dict[str, int] = {}
        for row in banner_job.rows:
            status = str(row.get("status") or "UNKNOWN")
            counts[status] = counts.get(status, 0) + 1
        result: dict[str, Any] = {
            "status": "completed",
            "job_id": banner_job.job_id,
            "backend": self.backend(),
            "requested": len(rows),
            "summary": counts,
            "posted": counts.get("UPDATED", 0),
            "unchanged": counts.get("NO_CHANGE", 0),
            "failed": counts.get("FAILED", 0),
        }
        if overflow:
            # Truthful rather than silent: the rest are still postable by hand
            # from this job's report, and saying nothing would hide them.
            result["not_sent"] = overflow
            result["message"] = (
                f"{overflow} further student(s) were not sent — a Banner batch is capped at "
                f"{MAX_BATCH_ROWS} rows. Post them from this job's report."
            )
        return result

    def update_student_emails(
        self,
        rows: Iterable[dict[str, Any]],
        *,
        dry_run: bool = True,
    ) -> ImportJob:
        self.reload_config()
        requested_rows = list(rows)
        if not requested_rows:
            raise ValueError("Provide at least one student email update.")
        if len(requested_rows) > MAX_BATCH_ROWS:
            raise ValueError(f"A Banner email batch is limited to {MAX_BATCH_ROWS} rows.")

        client = self.build_client()
        backend = self.backend()
        requested_by = (self.settings.ad_bind_user or "argos-ad-importer").strip()
        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="banner_email_update",
            target_ou="Banner",
        )

        seen_ids: set[str] = set()
        for requested in requested_rows:
            raw_id = str(requested.get("student_id") or "")
            raw_email = str(requested.get("email_address") or requested.get("email") or "")
            request_id = str(requested.get("request_id") or uuid.uuid4())
            row: dict[str, Any] = {
                "action": "UPDATE_BANNER_EMAIL",
                "student_id": raw_id.strip(),
                "email_address": raw_email.strip().lower(),
                "request_id": request_id,
                "dry_run": dry_run,
                "backend": backend,
            }

            try:
                update = normalize_update(
                    raw_id,
                    raw_email,
                    allowed_domains=self.allowed_domains,
                )
                row["student_id"] = update.student_id
                row["email_address"] = update.email_address

                if update.student_id in seen_ids:
                    row.update(
                        status="DUPLICATE_REQUEST",
                        changed=False,
                        message="Student ID appears more than once in this batch; only the first row was sent.",
                    )
                    job.rows.append(row)
                    continue
                seen_ids.add(update.student_id)

                result = client.update_student_email(
                    student_id=update.student_id,
                    email_address=update.email_address,
                    dry_run=dry_run,
                    requested_by=requested_by,
                    request_id=request_id,
                )
                changed = self._as_bool(self._row_value(result, "changed", default=False))
                remote_status = str(self._row_value(result, "status", default="")).upper()
                if dry_run:
                    status = "DRY_RUN"
                elif not changed or remote_status in {"NO_CHANGE", "UNCHANGED"}:
                    status = "NO_CHANGE"
                else:
                    status = "UPDATED"

                row.update(
                    status=status,
                    remote_status=remote_status,
                    changed=changed,
                    pidm=self._row_value(result, "pidm"),
                    email_type=self._row_value(
                        result,
                        "email_type",
                        default=(
                            self.settings.banner_db_email_code
                            if isinstance(client, BannerOracleClient)
                            else self.settings.banner_email_type_code
                        ),
                    ),
                    old_email=self._row_value(result, "old_email", "previous_email"),
                    new_email=self._row_value(
                        result,
                        "new_email",
                        "email_address",
                        default=update.email_address,
                    ),
                    banner_action=self._row_value(result, "action"),
                    # Carried onto the row so the account card can show what a
                    # post would disturb beyond the address itself: a row ended
                    # under this code. Nothing under another code is touched.
                    superseded_emails=self._row_value(result, "superseded_emails", default=[]),
                    message=self._row_value(result, "message", "detail"),
                )
            except (ValueError, BannerEmailApiError, BannerOracleError) as exc:
                row.update(status="FAILED", changed=False, message=str(exc))
                if isinstance(exc, BannerEmailApiError):
                    row["http_status"] = exc.status_code
            except Exception as exc:  # keep a batch moving when one remote row fails
                row.update(status="FAILED", changed=False, message=str(exc))
            job.rows.append(row)

        self.audit.summarize(job)
        job.issues = [
            {
                "code": "BANNER_EMAIL_BATCH_COMPLETE",
                "message": (
                    f"Processed {len(job.rows)} Banner student email row(s) "
                    f"in {'dry-run' if dry_run else 'live'} mode."
                ),
            }
        ]
        self.audit.save_job(job)
        return job
