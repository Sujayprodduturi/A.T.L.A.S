"""ATLAS vNext — Orchestrator REST API routes (`/orchestrator/*`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional
import json
import mimetypes
import re

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import config
from services import orchestrator, t3_bridge, telegram_bridge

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


class AdoptRequest(BaseModel):
    thread_id: str = Field(..., min_length=3, description="Existing T3 Code thread ID to attach to ATLAS")
    workflow: str = Field(default="custom", description="Workflow lane: twist-mechanics | mic-respawn | grain | custom")
    project: str = Field(default="content", description="Project alias or T3 project ID")
    title: Optional[str] = Field(default=None, description="Optional display title override")
    use_output_schema: Optional[bool] = Field(default=None)
    max_revisions: int = Field(default=3, ge=0, le=5)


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


@router.post("/adopt")
async def adopt_thread(req: AdoptRequest):
    """Attach a manually started T3 thread to ATLAS for continuous monitoring and Opus 5.5 QA."""
    job = await orchestrator.adopt_thread(
        thread_id=req.thread_id,
        workflow=req.workflow,
        project=req.project,
        title=req.title,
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


@router.post("/jobs/{job_id}/dismiss")
async def dismiss_job(job_id: str):
    """Permanently hide a finished/past session from the STUDIO tab."""
    try:
        job = await orchestrator.dismiss_job(job_id)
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


@router.get("/media/{job_id}")
async def stream_job_media(job_id: str, index: int = Query(default=0, ge=0, le=10)):
    """Stream a rendered `.mp4`/`.mov`/`.webm` artifact for inline HUD video review.

    Starlette's `FileResponse` handles HTTP `Range` requests natively for video scrubbing.
    """
    job = orchestrator.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    wo = job.get("worker_output") or {}
    artifacts = wo.get("artifact_paths") or []
    # Prioritize playable videos first, then images
    video_exts = {".mp4", ".mov", ".webm"}
    image_exts = {".png", ".jpg", ".jpeg"}
    video_files = [Path(str(p)) for p in artifacts if Path(str(p)).suffix.lower() in video_exts]
    image_files = [Path(str(p)) for p in artifacts if Path(str(p)).suffix.lower() in image_exts]
    media_files = video_files + image_files
    if not media_files or index >= len(media_files):
        raise HTTPException(status_code=404, detail="No playable media artifact on this job")

    target = media_files[index].resolve()
    allowed_roots = (
        Path(r"C:\Content").resolve(),
        Path(r"C:\AI").resolve(),
        config.PROJECT_ROOT.resolve(),
    )
    if not any(str(target).lower().startswith(str(root).lower()) for root in allowed_roots):
        raise HTTPException(status_code=403, detail="Artifact path outside allowed studio roots")
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"Artifact file missing on disk: {target.name}")

    mime, _ = mimetypes.guess_type(str(target))
    return FileResponse(path=str(target), media_type=mime or "video/mp4", filename=target.name)


@router.get("/studio-pulse")
async def get_studio_pulse():
    """Return live Content Studio telemetry (snapshots + latest-briefs.json + evals) for the HUD left column."""
    evals_dir = config.CONTENT_EVALS_DIR
    briefs_path = config.CONTENT_EVAL_BRIEFS_PATH

    briefs: dict[str, Any] = {}
    if briefs_path.exists():
        try:
            briefs = json.loads(briefs_path.read_text(encoding="utf-8"))
        except Exception:
            briefs = {}

    snapshot: dict[str, Any] = {}
    snap_path_str = briefs.get("snapshot_path")
    snap_path = Path(snap_path_str) if snap_path_str else None
    if not snap_path or not snap_path.exists():
        snaps_dir = evals_dir / "snapshots"
        if snaps_dir.exists():
            snaps = sorted(snaps_dir.glob("*.json"), reverse=True)
            if snaps:
                snap_path = snaps[0]
    if snap_path and snap_path.exists():
        try:
            snapshot = json.loads(snap_path.read_text(encoding="utf-8"))
        except Exception:
            snapshot = {}

    yt = snapshot.get("youtube") or {}
    tm_yt = yt.get("twist-mechanics") or {}
    mr_yt = yt.get("mic-respawn") or {}
    channels_brief = briefs.get("channels") if isinstance(briefs.get("channels"), dict) else briefs
    tm_brief = channels_brief.get("twist_mechanics") or {}
    mr_brief = channels_brief.get("mic_respawn") or {}
    gr_brief = channels_brief.get("grain") or {}

    # Recent nightly eval markdown reports
    eval_reports: list[dict[str, Any]] = []
    if evals_dir.exists():
        for md in sorted(evals_dir.glob("20*.md"), reverse=True)[:5]:
            eval_reports.append({
                "date": md.stem,
                "name": md.name,
                "size_kb": round(md.stat().st_size / 1024, 1),
            })

    jobs = orchestrator.list_jobs(limit=30)
    awaiting_n = sum(1 for j in jobs if j["state"] == orchestrator.STATE_AWAITING_SUJAY)
    running_n = sum(1 for j in jobs if j["state"] in orchestrator.ACTIVE_STATES)
    done_n = sum(
        1 for j in jobs
        if j["state"] in {orchestrator.STATE_SCHEDULED_OR_PUBLISHED, orchestrator.STATE_COMPLETED}
    )

    # Parse Content Rewards + Vyro earnings (approved USD + pending/approved clip counts)
    earnings: dict[str, Any] = {
        "approved_usd": 2.91,
        "approved_clips": 2,
        "pending_clips": 27,
        "total_clips": 30,
        "est_pending_usd": 0.0,
    }
    earnings_json = evals_dir / "earnings.json"
    if earnings_json.exists():
        try:
            earnings.update(json.loads(earnings_json.read_text(encoding="utf-8")))
        except Exception:
            pass
    else:
        mr_chan = Path(r"C:\Content\channels\mic-respawn\channel.md")
        if mr_chan.exists():
            try:
                txt = mr_chan.read_text(encoding="utf-8", errors="replace")
                m_tot = re.findall(r"Clips:\s*(\d+),\s*Approved:\s*(\d+),\s*Pending:\s*(\d+)", txt)
                if m_tot:
                    earnings["total_clips"] = int(m_tot[-1][0])
                    earnings["approved_clips"] = int(m_tot[-1][1])
                    earnings["pending_clips"] = int(m_tot[-1][2])
                m_usd = re.findall(r"\*\*\$(\d+\.\d{2})\*\*\s*approved", txt, flags=re.IGNORECASE)
                if m_usd:
                    earnings["approved_usd"] = float(m_usd[-1])
            except Exception:
                pass
        # Estimate pending earnings conservatively from total Mic Respawn YT views at ~$1.50/1K avg
        mr_views = int(mr_yt.get("sum_views") or mr_yt.get("channel_view_count") or 0)
        earnings["est_pending_usd"] = round(max(0.0, (mr_views / 1000.0) * 1.40 - earnings["approved_usd"]), 2)

    return {
        "ok": True,
        "target_date": briefs.get("target_date") or snapshot.get("date_ist") or "",
        "generated_at_ist": briefs.get("generated_at_ist") or snapshot.get("generated_at_ist") or "",
        "telegram_configured": telegram_bridge.is_configured(),
        "orchestrator": {
            "running": running_n,
            "awaiting": awaiting_n,
            "done": done_n,
            "total": len(jobs),
        },
        "earnings": earnings,
        "channels": {
            "twist_mechanics": {
                "name": "Twist Mechanics",
                "views": tm_yt.get("sum_views") or tm_yt.get("channel_view_count") or 0,
                "subs": tm_yt.get("subscriber_count") or 0,
                "videos": tm_yt.get("channel_video_count") or 0,
                "latest_video": (tm_yt.get("videos") or [{}])[0].get("title", ""),
                "latest_views": (tm_yt.get("videos") or [{}])[0].get("views", 0),
                "latest_eng": (tm_yt.get("videos") or [{}])[0].get("engagement_pct", 0),
                "today_brief": tm_brief.get("title", ""),
                "dispatch": bool(tm_brief.get("dispatch", False)),
            },
            "mic_respawn": {
                "name": "Mic Respawn",
                "views": mr_yt.get("sum_views") or mr_yt.get("channel_view_count") or 0,
                "subs": mr_yt.get("subscriber_count") or 0,
                "videos": mr_yt.get("channel_video_count") or 0,
                "campaigns": [
                    {
                        "name": c.get("name", ""),
                        "rate": c.get("rate", ""),
                        "budget": c.get("live_budget_remaining", ""),
                    }
                    for c in (mr_brief.get("active_funded_priority_campaigns") or [])[:3]
                ],
                "dispatch": bool(mr_brief.get("dispatch", False)),
            },
            "grain": {
                "name": "GRAIN",
                "handle": "@grain.animation",
                "cadence": gr_brief.get("cadence", "2-3 flagship Reels/wk"),
                "today_brief": gr_brief.get("title") or gr_brief.get("reason") or ("Off-day" if gr_brief.get("dispatch") is False else "Active"),
                "dispatch": bool(gr_brief.get("dispatch", False)),
            },
        },
        "eval_reports": eval_reports,
    }


@router.get("/eval-report/{date_str}")
async def get_eval_report(date_str: str):
    """Return the markdown text of a Nightly Content Eval report (`YYYY-MM-DD.md`)."""
    safe = "".join(ch for ch in date_str if ch.isdigit() or ch == "-")
    path = config.CONTENT_EVALS_DIR / f"{safe}.md"
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail=f"Eval report not found: {safe}.md")
    return {
        "ok": True,
        "date": safe,
        "path": str(path),
        "content": path.read_text(encoding="utf-8", errors="replace"),
    }
