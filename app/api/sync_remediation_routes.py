"""Guided sync remediation API routes (register from routes.py)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.security.dry_run import DryRunnable
from app.services.sync_remediation_service import SyncRemediationService

router = APIRouter()


def get_sync_remediation_service() -> SyncRemediationService:
    return SyncRemediationService()


class SyncRemediationAnalyzeRequest(BaseModel):
    row: dict[str, Any]
    object_lookup: str = ""


class SyncRemediationPlanRequest(BaseModel):
    row: dict[str, Any]
    answers: dict[str, Any] = Field(default_factory=dict)
    object_lookup: str = ""


class SyncRemediationExecuteRequest(DryRunnable):
    row: dict[str, Any]
    step_id: str = ""
    one_click: bool = False
    answers: dict[str, Any] = Field(default_factory=dict)
    object_lookup: str = ""


@router.post("/ad/sync/remediation/analyze")
async def analyze_sync_remediation(request: SyncRemediationAnalyzeRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            get_sync_remediation_service().analyze,
            request.row,
            object_lookup=request.object_lookup,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ad/sync/remediation/plan")
async def plan_sync_remediation(request: SyncRemediationPlanRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            get_sync_remediation_service().plan,
            request.row,
            answers=request.answers,
            object_lookup=request.object_lookup,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/ad/sync/remediation/execute")
async def execute_sync_remediation(request: SyncRemediationExecuteRequest) -> dict[str, Any]:
    service = get_sync_remediation_service()
    try:
        if request.one_click:
            return await asyncio.to_thread(
                service.execute_one_click,
                request.row,
                answers=request.answers,
                dry_run=request.dry_run,
                object_lookup=request.object_lookup,
            )
        if not request.step_id:
            raise ValueError("step_id is required unless one_click is true.")
        result = await asyncio.to_thread(
            service.execute_step,
            request.row,
            step_id=request.step_id,
            answers=request.answers,
            dry_run=request.dry_run,
            object_lookup=request.object_lookup,
        )
        job_id = result.get("job_id")
        if job_id:
            from app.audit.logger import build_audit_logger

            job = build_audit_logger().load_job(job_id)
            if job is not None:
                return {
                    "job_id": job.job_id,
                    "run_type": job.run_type,
                    "dry_run": job.dry_run,
                    "summary": job.summary,
                    "rows": job.rows,
                    "step_id": result.get("step_id"),
                    "kind": result.get("kind"),
                }
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
