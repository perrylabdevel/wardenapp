from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.security.dry_run import DryRunnable
from app.services.banner_email_service import BannerEmailService, MAX_BATCH_ROWS

router = APIRouter(prefix="/api/banner", tags=["Banner"])


class BannerStudentEmailItem(BaseModel):
    student_id: str = Field(min_length=3, max_length=20)
    email_address: str = Field(min_length=3, max_length=254)
    request_id: str = Field(default="", max_length=64)


# Both of these write to Banner, which is the system of record — a heavier place
# to be wrong than AD, because AD is downstream of it. So they carry the commit
# gate like every other live write: `dry_run` comes from DryRunnable, and an
# account without `write.execute` can rehearse a Banner update and not perform
# one. This is what the structural test in tests/test_dry_run_authz.py exists to
# enforce; a `dry_run: bool = True` of their own would have opted them out.
class BannerStudentEmailRequest(BannerStudentEmailItem, DryRunnable):
    pass


class BannerStudentEmailBatchRequest(DryRunnable):
    rows: list[BannerStudentEmailItem] = Field(min_length=1, max_length=MAX_BATCH_ROWS)
    # The job report the rows were posted from. A live post records each
    # Banner answer back on that job's rows, so a pilot migration report can
    # say which students still need posting.
    source_job_id: str | None = None


def get_banner_email_service() -> BannerEmailService:
    return BannerEmailService()


def _job_response(job) -> dict[str, Any]:
    reports = job.report_paths()
    return {
        "job_id": job.job_id,
        "created_at": job.created_at,
        "run_type": job.run_type,
        "dry_run": job.dry_run,
        "summary": job.summary,
        "issues": job.issues,
        "rows": job.rows,
        "row_count": len(job.rows),
        "reports": reports,
        "report_urls": {
            key: f"/api/jobs/{job.job_id}/report/{key.replace('_csv', '')}" for key in reports
        },
    }


@router.get("/student-email/status")
def banner_student_email_status() -> dict[str, Any]:
    return get_banner_email_service().configuration_status()


@router.post("/student-email")
async def update_banner_student_email(request: BannerStudentEmailRequest) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_banner_email_service().update_student_emails,
            [request.model_dump(exclude={"dry_run"})],
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _job_response(job)


@router.post("/student-email/batch")
async def update_banner_student_email_batch(
    request: BannerStudentEmailBatchRequest,
) -> dict[str, Any]:
    try:
        job = await asyncio.to_thread(
            get_banner_email_service().update_student_emails,
            [row.model_dump() for row in request.rows],
            dry_run=request.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if request.source_job_id and not request.dry_run:
        _record_on_source_job(request.source_job_id, job)
    return _job_response(job)


def _record_on_source_job(source_job_id: str, banner_job) -> None:
    """Stamp Banner's answers onto the pilot migration job they were posted from.

    Best effort: Banner has already been written, and failing the request over
    a report annotation would invite posting the same batch twice.
    """
    from app.services.student_pilot_migration_service import stamp_banner_results

    try:
        audit = get_banner_email_service().audit
        source = audit.load_job(source_job_id)
        if source is None or source.run_type != "user_pilot_migration" or source.dry_run:
            return
        if stamp_banner_results(source, banner_job):
            audit.save_job(source)
    except Exception:  # noqa: BLE001
        logging.getLogger("warden.banner").exception(
            "Could not record Banner results on job %s", source_job_id
        )
