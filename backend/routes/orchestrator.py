"""ATLAS vNext — Orchestrator REST API routes (`/orchestrator/*`)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from services import orchestrator, t3_bridge

router = APIRouter(prefix="/orchestrator", tags=["orchestrator"])


class DispatchRequest(BaseModel):
    project: str = Field(default="content", description="Project alias ('content', 'atlas', 'copilot', 'agent-stack') or T3 project ID")
    workflow: str = Field(default="custom", description="Workflow template: twist-mechanics | mic-respawn | grain | dry-run | custom")
    message: str = Field(..., min_length=1, description="Prompt / task instructions for the T3 worker")
    title: Optional[str] = Field(default=None, description="Optional thread title")
    provider: Optional[str] = Field(default=None, description="Optional T3 provider instance id")
    model: Optional[str] = Field(default=None, description="Optional T3 model slug")
    options: Optional[dict[str, str]] = Field(default=None, description="Optional model options (requires provider + model)")
    use_output_schema: Optional[bool] = Field(default=None, description="Override template default for --output-schema")
    max_revisions: int = Field(default=3, ge=0, le=5)


class ApproveRequest(BaseModel):
    note: str = Field(default="")
    publish_at_ist: str = Field(default="")


class ReviseRequest(BaseModel):
    feedback: str = Field(..., min_length=1)


class CancelRequest(BaseModel):
    reason: str = Field(default="Cancelled by user")


class CallbackRequest(BaseModel):
    job_id: Optional[str] = None
    thread_id: Optional[str] = None
    link: Optional[str] = None
    status: str = "completed"
    exit_code: int = 0
    output: Optional[dict[str, Any]] = None
    reply: Optional[str] = None
    summary: Optional[str] = None
    error: Optional[str] = None


@router.post("/dispatch")
async def dispatch_job(req: DispatchRequest):
    job = await orchestrator.dispatch_job(
        project=req.project,
        workflow=req.workflow,
        message=req.message,
        title=req.title,
        provider=req.provider,
        model=req.model,
        options=req.options,
        use_output_schema=req.use_output_schema,
        max_revisions=req.max_revisions,
    )
    return {"ok": True, "job": job}


@router.get("/jobs")
async def list_jobs(
    state: Optional[str] = Query(default=None),
    workflow: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    jobs = orchestrator.list_jobs(state=state, workflow=workflow, limit=limit)
    awaiting = [j for j in jobs if j["state"] == orchestrator.STATE_AWAITING_SUJAY]
    active = [j for j in jobs if j["state"] in orchestrator.ACTIVE_STATES]
    return {
        "ok": True,
        "count": len(jobs),
        "active_count": len(active),
        "awaiting_count": len(awaiting),
        "jobs": jobs,
    }


@router.get("/jobs/{job_id}")
async def get_job_detail(job_id: str, include_messages: bool = Query(default=False)):
    job = orchestrator.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    thread_messages = None
    if include_messages and job.get("thread_id"):
        try:
            info = await t3_bridge.show_thread(job["thread_id"], messages=10)
            thread_messages = info.get("messages", [])
        except Exception as exc:
            thread_messages = [{"role": "system", "text": f"Could not fetch thread messages: {exc}"}]

    return {"ok": True, "job": job, "thread_messages": thread_messages}


@router.post("/jobs/{job_id}/approve")
async def approve_job(job_id: str, req: ApproveRequest = ApproveRequest()):
    try:
        job = await orchestrator.approve_job(
            job_id,
            note=req.note,
            publish_at_ist=req.publish_at_ist,
        )
        return {"ok": True, "job": job}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/revise")
async def revise_job(job_id: str, req: ReviseRequest):
    try:
        job = await orchestrator.revise_job(job_id, req.feedback, by_supervisor=False)
        return {"ok": True, "job": job}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, req: CancelRequest = CancelRequest()):
    try:
        job = await orchestrator.cancel_job(job_id, reason=req.reason)
        return {"ok": True, "job": job}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/callback")
async def orchestrator_callback(req: CallbackRequest):
    res = await orchestrator.handle_callback(req.model_dump())
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "Job not found"))
    return res


@router.post("/morning-dispatch")
async def trigger_morning_dispatch(force: bool = Query(default=False)):
    """Manually trigger the 08:00 IST / 11:30 JST morning dispatch from latest-briefs.json."""
    return await orchestrator.run_morning_dispatch(force=force)
