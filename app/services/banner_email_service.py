from __future__ import annotations

import uuid
from typing import Any, Iterable

from app.audit.logger import ImportJob, build_audit_logger
from app.banner.client import BannerEmailApiClient, BannerEmailApiConfig, BannerEmailApiError
from app.banner.models import normalize_update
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


class BannerEmailService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())
        self.allowed_domains = allowed_student_email_domains(self.config)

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

    def configuration_status(self) -> dict[str, Any]:
        required = [
            self.settings.banner_email_api_url,
            self.settings.banner_email_token_url,
            self.settings.banner_email_client_id,
            self.settings.banner_email_client_secret,
            self.settings.banner_email_type_code,
        ]
        return {
            "configured": all(bool(str(value or "").strip()) for value in required),
            "endpoint_url": self.settings.banner_email_api_url,
            "token_url": self.settings.banner_email_token_url,
            "email_type_code": self.settings.banner_email_type_code,
            "allowed_domains": sorted(self.allowed_domains),
            "verify_tls": bool(self.settings.banner_email_verify_tls),
            "max_batch_rows": MAX_BATCH_ROWS,
        }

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

        client = BannerEmailApiClient(self._api_config())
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
                        default=self.settings.banner_email_type_code,
                    ),
                    old_email=self._row_value(result, "old_email", "previous_email"),
                    new_email=self._row_value(
                        result,
                        "new_email",
                        "email_address",
                        default=update.email_address,
                    ),
                    message=self._row_value(result, "message", "detail"),
                )
            except (ValueError, BannerEmailApiError) as exc:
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
