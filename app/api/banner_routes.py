from __future__ import annotations

import asyncio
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
    return _job_response(job)
