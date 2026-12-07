"""ATLAS vNext — T3 Code Orchestrator, SQLite Job Ledger, and Completion Supervision.

Manages dispatched T3 Code worker sessions across Content Studio (Twist Mechanics,
Mic Respawn, GRAIN) and product repos:
  - Persistent SQLite job ledger (`C:\\A.T.L.A.S\\.orchestrator\\jobs.db`)
  - Channel workflow prompt templates scoped to C:\\Content
  - Background `--wait` completion watchers + 60s recovery poller (`poll_active_jobs`)
  - WebSocket broadcasts (`job_updated`, `approval_needed`, `job_completed`)
  - Hooks for Phase 2 QA Supervisor & Tiered Publish Gate
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from config import (
    CONTENT_EVAL_BRIEFS_PATH,
    ORCHESTRATOR_DB,
    T3_DEFAULT_MODEL,
    T3_DEFAULT_PROVIDER,
    T3_PROJECTS,
    WORKER_OUTPUT_SCHEMA_PATH,
)
from services import t3_bridge

logger = logging.getLogger("atlas.orchestrator")

IST = timezone(timedelta(hours=5, minutes=30))
JST = timezone(timedelta(hours=9))

# ─── Job States ───
STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_INSPECTING = "inspecting"
STATE_AWAITING_SUJAY = "awaiting_sujay"
STATE_DISPATCHED_TO_PUBLISH = "dispatched_to_publish"
STATE_SCHEDULED_OR_PUBLISHED = "scheduled_or_published"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"

ACTIVE_STATES = {STATE_QUEUED, STATE_RUNNING, STATE_INSPECTING, STATE_DISPATCHED_TO_PUBLISH}
TERMINAL_STATES = {STATE_SCHEDULED_OR_PUBLISHED, STATE_COMPLETED, STATE_FAILED, STATE_CANCELLED}

# ─── Channel Workflow Templates ───
WORKFLOW_TEMPLATES: dict[str, dict[str, Any]] = {
    "twist-mechanics": {
        "project": "content",
        "use_output_schema": True,
        "preamble": (
            "[ATLAS Autonomous Brief — Twist Mechanics]\n"
            "This run was dispatched by ATLAS from an approved daily brief; you may proceed "
            "without pausing for check-same-page, but MUST pass all 5 independent video-reviewer "
            "stages (Track A + Track B), enforce 2026-12-05 density rules (make_voice.py --max-pause 0.08, "
            "pauses <= 6%, near-still <= 6%, hero head 25-40%, visual rival-loses payoff, zero summary epilogue), "
            "and STOP at the Tiered Publish Gate (escalate_to_sujay). Return structured JSON matching "
            "C:\\Content\\plans\\worker-output-schema.json.\n\n"
        ),
    },
    "mic-respawn": {
        "project": "content",
        "use_output_schema": True,
        "preamble": (
            "[ATLAS Autonomous Brief — Mic Respawn]\n"
            "This run was dispatched by ATLAS from an approved daily brief; you may proceed "
            "without pausing for check-same-page. Verify live remaining campaign budget > $0 BEFORE "
            "rendering any paid clip, enforce >= 1% engagement debate/opinion trigger + pinned opinion comment, "
            "run independent video-reviewer (Track A + Track B), and verify copyright status. "
            "Return structured JSON matching C:\\Content\\plans\\worker-output-schema.json.\n\n"
        ),
    },
    "grain": {
        "project": "content",
        "use_output_schema": True,
        "preamble": (
            "[ATLAS Autonomous Brief — GRAIN (@grain.animation)]\n"
            "This run was dispatched by ATLAS from an approved brief (2-3 flagship Reels/week ONLY). "
            "Enforce studio-grade editorial2d / flat2d ONLY — ZERO paper-craft, claymation, ink-wash, or smaller styles. "
            "Pass all 5 independent video-reviewer stages (script -> storyboard -> keyframes -> clips -> final video/cover), "
            "target grain_pixel upload route, and STOP at the Tiered Publish Gate (escalate_to_sujay). "
            "Return structured JSON matching C:\\Content\\plans\\worker-output-schema.json.\n\n"
        ),
    },
    "dry-run": {
        "project": "content",
        "use_output_schema": False,
        "preamble": "",
    },
    "custom": {
        "project": None,
        "use_output_schema": False,
        "preamble": "",
    },
}


def _now_iso() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def resolve_project_id(project: str) -> str:
    """Resolve a friendly alias ('content', 'atlas', 'copilot', 'agent-stack') to its T3 project ID."""
    key = (project or "").strip().lower()
    if key in T3_PROJECTS:
        return T3_PROJECTS[key]
    return project


# ─── WebSocket & Runtime State ───
_ws_manager = None
_watchers: dict[str, asyncio.Task] = {}
_db_path_override: Optional[Path] = None

# Optional Phase 2 QA supervisor callback:
# async def supervisor(job: dict, worker_result: dict) -> dict
_qa_supervisor: Optional[Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]] = None


def attach_ws(ws_manager) -> None:
    global _ws_manager
    _ws_manager = ws_manager


def set_qa_supervisor(
    fn: Optional[Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]]
) -> None:
    global _qa_supervisor
    _qa_supervisor = fn


def set_db_path(path: Optional[Path]) -> None:
    """Override SQLite DB path (primarily for unit tests)."""
    global _db_path_override
    _db_path_override = path


def get_db_path() -> Path:
    return _db_path_override or ORCHESTRATOR_DB


def _connect() -> sqlite3.Connection:
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Initialize SQLite schema for the orchestrator job ledger."""
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                project TEXT NOT NULL,
                project_id TEXT NOT NULL,
                workflow TEXT NOT NULL,
                title TEXT NOT NULL,
                prompt TEXT NOT NULL,
                thread_id TEXT DEFAULT '',
                thread_link TEXT DEFAULT '',
                state TEXT NOT NULL,
                revision_count INTEGER NOT NULL DEFAULT 0,
                max_revisions INTEGER NOT NULL DEFAULT 3,
                provider TEXT DEFAULT '',
                model TEXT DEFAULT '',
                use_output_schema INTEGER NOT NULL DEFAULT 0,
                worker_output_json TEXT DEFAULT '',
                qa_verdict TEXT DEFAULT '',
                qa_notes TEXT DEFAULT '',
                last_reply TEXT DEFAULT '',
                error TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS job_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                detail TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            );

            CREATE TABLE IF NOT EXISTS dispatch_locks (
                dispatch_date TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                dispatched_at TEXT NOT NULL,
                job_ids_json TEXT DEFAULT '[]'
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state);
            CREATE INDEX IF NOT EXISTS idx_jobs_updated ON jobs(updated_at DESC);
            """
        )


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    raw_out = d.get("worker_output_json") or ""
    if raw_out:
        try:
            d["worker_output"] = json.loads(raw_out)
        except json.JSONDecodeError:
            d["worker_output"] = None
    else:
        d["worker_output"] = None
    d["use_output_schema"] = bool(d.get("use_output_schema"))
    return d


def _record_event(conn: sqlite3.Connection, job_id: str, event_type: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO job_events (job_id, event_type, detail, created_at) VALUES (?, ?, ?, ?)",
        (job_id, event_type, detail[:2000], _now_iso()),
    )


async def _broadcast(event_name: str, job: dict[str, Any], extra: Optional[dict[str, Any]] = None) -> None:
    if not _ws_manager:
        return
    payload: dict[str, Any] = {"event": event_name, "data": {"job": job}}
    if extra:
        payload["data"].update(extra)
    try:
        await _ws_manager.broadcast(payload)
    except Exception as exc:
        logger.debug("WS broadcast %s failed: %s", event_name, exc)


def get_job(job_id: str) -> Optional[dict[str, Any]]:
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        job = _row_to_job(row)
        events = conn.execute(
            "SELECT event_type, detail, created_at FROM job_events WHERE job_id = ? ORDER BY id DESC LIMIT 25",
            (job_id,),
        ).fetchall()
        job["events"] = [dict(e) for e in events]
        return job


def list_jobs(
    *,
    state: Optional[str] = None,
    workflow: Optional[str] = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    init_db()
    clauses: list[str] = []
    params: list[Any] = []
    if state:
        clauses.append("state = ?")
        params.append(state)
    if workflow:
        clauses.append("workflow = ?")
        params.append(workflow)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 200)))
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM jobs {where} ORDER BY updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [_row_to_job(r) for r in rows]


def update_job(job_id: str, *, event_type: Optional[str] = None, event_detail: str = "", **fields: Any) -> Optional[dict[str, Any]]:
    init_db()
    if not fields:
        return get_job(job_id)
    fields["updated_at"] = _now_iso()
    if "worker_output" in fields:
        wo = fields.pop("worker_output")
        fields["worker_output_json"] = json.dumps(wo, ensure_ascii=False) if wo is not None else ""

    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [job_id]
    with _connect() as conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id = ?", vals)
        if event_type:
            _record_event(conn, job_id, event_type, event_detail)
    return get_job(job_id)


def _extract_worker_output(result: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Extract structured JSON worker output from `t3_bridge` result or fallback JSON in reply."""
    out = result.get("output")
    if isinstance(out, dict):
        return out
    raw = result.get("raw")
    if isinstance(raw, dict) and isinstance(raw.get("output"), dict):
        return raw["output"]
    reply = result.get("reply") or ""
    if isinstance(reply, str) and "{" in reply and "}" in reply:
        # Try fenced ```json ... ``` or raw JSON object
        text = reply.strip()
        if "```json" in text:
            try:
                chunk = text.split("```json", 1)[1].split("```", 1)[0].strip()
                parsed = json.loads(chunk)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        try:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end > start:
                parsed = json.loads(text[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
        except Exception:
            pass
    return None


async def dispatch_job(
    *,
    project: str,
    message: str,
    workflow: str = "custom",
    title: Optional[str] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    options: Optional[dict[str, str]] = None,
    use_output_schema: Optional[bool] = None,
    max_revisions: int = 3,
    start_watcher: bool = True,
) -> dict[str, Any]:
    """Create a job in SQLite and dispatch a T3 Code worker thread."""
    init_db()
    tpl = WORKFLOW_TEMPLATES.get(workflow, WORKFLOW_TEMPLATES["custom"])
    effective_project = project or tpl.get("project") or "content"
    project_id = resolve_project_id(effective_project)
    effective_schema = tpl["use_output_schema"] if use_output_schema is None else use_output_schema
    full_prompt = f"{tpl['preamble']}{message}".strip()
    job_id = f"job_{uuid.uuid4().hex[:8]}"
    effective_title = title or f"[ATLAS:{workflow}] {message.splitlines()[0][:64]}"
    now = _now_iso()

    effective_provider = provider or T3_DEFAULT_PROVIDER
    effective_model = model or T3_DEFAULT_MODEL
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO jobs (
                id, project, project_id, workflow, title, prompt,
                state, revision_count, max_revisions, provider, model,
                use_output_schema, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                effective_project,
                project_id,
                workflow,
                effective_title,
                full_prompt,
                STATE_QUEUED,
                max_revisions,
                effective_provider,
                effective_model,
                1 if effective_schema else 0,
                now,
                now,
            ),
        )
        _record_event(conn, job_id, "queued", f"Dispatched workflow={workflow} project={effective_project}")

    job = get_job(job_id)
    assert job is not None
    await _broadcast("job_updated", job)

    if start_watcher:
        task = asyncio.create_task(
            _run_and_watch_job(
                job_id=job_id,
                options=options,
            ),
            name=f"atlas-orch-{job_id}",
        )
        _watchers[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: _watchers.pop(jid, None))

    return job


async def _run_and_watch_job(
    job_id: str,
    options: Optional[dict[str, str]] = None,
) -> None:
    """Launch the T3 thread with `--wait` and supervise its completion."""
    job = update_job(job_id, state=STATE_RUNNING, event_type="running", event_detail="Starting T3 thread (--wait)")
    if not job:
        return
    await _broadcast("job_updated", job)

    schema_path = WORKER_OUTPUT_SCHEMA_PATH if job["use_output_schema"] else None
    try:
        result = await t3_bridge.start_thread(
            project=job["project_id"],
            message=job["prompt"],
            title=job["title"],
            provider=job["provider"] or None,
            model=job["model"] or None,
            options=options,
            output_schema_path=schema_path,
            wait=True,
        )
    except Exception as exc:
        logger.exception("Job %s failed to start/wait", job_id)
        failed_job = update_job(
            job_id,
            state=STATE_FAILED,
            error=str(exc),
            event_type="failed",
            event_detail=str(exc),
        )
        if failed_job:
            await _broadcast("job_updated", failed_job)
        return

    await _handle_turn_result(job_id, result)


async def _send_and_watch_job(
    job_id: str,
    message: str,
    *,
    is_publish_order: bool = False,
) -> None:
    """Send a follow-up message (revision or publish order) to an existing T3 thread and wait."""
    job = get_job(job_id)
    if not job or not job.get("thread_id"):
        logger.warning("Cannot send message to job %s: missing thread_id", job_id)
        return

    next_state = STATE_DISPATCHED_TO_PUBLISH if is_publish_order else STATE_RUNNING
    job = update_job(
        job_id,
        state=next_state,
        event_type="publish_dispatched" if is_publish_order else "revision_sent",
        event_detail=message[:300],
    )
    if job:
        await _broadcast("job_updated", job)

    schema_path = WORKER_OUTPUT_SCHEMA_PATH if job and job["use_output_schema"] else None
    try:
        result = await t3_bridge.send_message(
            thread_id=job["thread_id"],
            message=message,
            output_schema_path=schema_path,
            wait=True,
        )
    except Exception as exc:
        logger.exception("Job %s follow-up turn failed", job_id)
        failed_job = update_job(
            job_id,
            state=STATE_FAILED,
            error=str(exc),
            event_type="failed",
            event_detail=str(exc),
        )
        if failed_job:
            await _broadcast("job_updated", failed_job)
        return

    if is_publish_order and result.get("status") == "completed":
        worker_out = _extract_worker_output(result)
        done_job = update_job(
            job_id,
            state=STATE_SCHEDULED_OR_PUBLISHED,
            last_reply=str(result.get("reply") or "")[:4000],
            worker_output=worker_out or job.get("worker_output"),
            event_type="scheduled_or_published",
            event_detail="Publish/schedule order completed",
        )
        if done_job:
            await _broadcast("job_completed", done_job)
        return

    await _handle_turn_result(job_id, result)


async def _handle_turn_result(job_id: str, result: dict[str, Any]) -> None:
    """Process a completed/waiting/failed T3 turn result."""
    current = get_job(job_id)
    if not current or current["state"] == STATE_CANCELLED:
        return

    thread_id = result.get("thread_id") or current.get("thread_id") or ""
    link = result.get("link") or current.get("thread_link") or ""
    reply_text = str(result.get("reply") or "")[:4000]
    worker_out = _extract_worker_output(result)
    status = result.get("status", "failed")

    job = update_job(
        job_id,
        thread_id=thread_id,
        thread_link=link,
        last_reply=reply_text,
        worker_output=worker_out,
        state=STATE_INSPECTING,
        event_type="turn_finished",
        event_detail=f"status={status} exit_code={result.get('exit_code')}",
    )
    if not job:
        return
    await _broadcast("job_updated", job)

    if status == "waiting_for_answer":
        escalated = update_job(
            job_id,
            state=STATE_AWAITING_SUJAY,
            qa_verdict="NEEDS_INPUT",
            qa_notes="Worker paused waiting for human input (exit code 2).",
            event_type="awaiting_sujay",
            event_detail="Worker requested human input",
        )
        if escalated:
            await _broadcast("approval_needed", escalated)
        return

    if status == "failed":
        err = result.get("stderr") or reply_text or "T3 worker returned exit code 1"
        failed = update_job(
            job_id,
            state=STATE_AWAITING_SUJAY if current["workflow"] in {"twist-mechanics", "mic-respawn", "grain"} else STATE_FAILED,
            error=err[:1000],
            event_type="worker_failed",
            event_detail=err[:500],
        )
        if failed:
            evt = "approval_needed" if failed["state"] == STATE_AWAITING_SUJAY else "job_updated"
            await _broadcast(evt, failed)
        return

    # If Phase 2 QA supervisor is registered, run it for content workflows
    if _qa_supervisor is not None and job["workflow"] in {"twist-mechanics", "mic-respawn", "grain"}:
        await _qa_supervisor(job, result)
        return

    # Phase 1 default completion path (dry-run / custom jobs without QA supervisor)
    completed = update_job(
        job_id,
        state=STATE_COMPLETED,
        qa_verdict="PASS" if worker_out or reply_text else "DONE",
        event_type="completed",
        event_detail="Worker turn completed cleanly",
    )
    if completed:
        await _broadcast("job_completed", completed)


async def approve_job(
    job_id: str,
    *,
    note: str = "",
    publish_at_ist: str = "",
) -> dict[str, Any]:
    """Approve an awaiting job and dispatch the publish/schedule order to its T3 thread."""
    job = get_job(job_id)
    if not job:
        raise KeyError(f"Job not found: {job_id}")
    if not job.get("thread_id"):
        raise ValueError(f"Job {job_id} has no T3 thread_id yet")

    parts = ["[ATLAS Approval from Sujay] Approved. Proceed to schedule/publish per channel rules."]
    if publish_at_ist:
        parts.append(f"Target schedule time: {publish_at_ist}.")
    if note:
        parts.append(f"Additional note: {note}")
    parts.append("Confirm live/scheduled URLs and update channel logs, then return updated JSON.")
    order = " ".join(parts)

    task = asyncio.create_task(
        _send_and_watch_job(job_id, order, is_publish_order=True),
        name=f"atlas-orch-pub-{job_id}",
    )
    _watchers[job_id] = task
    task.add_done_callback(lambda _t, jid=job_id: _watchers.pop(jid, None))

    updated = update_job(
        job_id,
        state=STATE_DISPATCHED_TO_PUBLISH,
        event_type="approved",
        event_detail=note or "Approved by Sujay",
    )
    assert updated is not None
    await _broadcast("job_updated", updated)
    return updated


async def revise_job(
    job_id: str,
    feedback: str,
    *,
    by_supervisor: bool = False,
) -> dict[str, Any]:
    """Send revision instructions back to the worker's existing T3 thread."""
    job = get_job(job_id)
    if not job:
        raise KeyError(f"Job not found: {job_id}")
    if not job.get("thread_id"):
        raise ValueError(f"Job {job_id} has no T3 thread_id yet")

    next_rev = int(job["revision_count"]) + 1
    prefix = "[ATLAS QA Revision]" if by_supervisor else "[Revision Requested by Sujay]"
    msg = (
        f"{prefix} (Revision {next_rev}/{job['max_revisions']})\n"
        f"{feedback}\n\n"
        "Apply these fixes, re-run verification/video-reviewer, and return updated status."
    )

    updated = update_job(
        job_id,
        revision_count=next_rev,
        state=STATE_RUNNING,
        qa_notes=feedback[:1000],
        event_type="revision_requested",
        event_detail=f"rev={next_rev} by={'supervisor' if by_supervisor else 'sujay'}: {feedback[:300]}",
    )
    assert updated is not None
    await _broadcast("job_updated", updated)

    task = asyncio.create_task(
        _send_and_watch_job(job_id, msg, is_publish_order=False),
        name=f"atlas-orch-rev-{job_id}-{next_rev}",
    )
    _watchers[job_id] = task
    task.add_done_callback(lambda _t, jid=job_id: _watchers.pop(jid, None))
    return updated


async def cancel_job(job_id: str, reason: str = "Cancelled by user") -> dict[str, Any]:
    """Cancel a tracked job cleanly (cancels local watcher task if running)."""
    job = get_job(job_id)
    if not job:
        raise KeyError(f"Job not found: {job_id}")

    watcher = _watchers.pop(job_id, None)
    if watcher and not watcher.done():
        watcher.cancel()

    updated = update_job(
        job_id,
        state=STATE_CANCELLED,
        error=reason,
        event_type="cancelled",
        event_detail=reason,
    )
    assert updated is not None
    await _broadcast("job_updated", updated)
    return updated


async def handle_callback(payload: dict[str, Any]) -> dict[str, Any]:
    """Handle an explicit push callback from a worker or scheduled task."""
    job_id = payload.get("job_id")
    thread_id = payload.get("thread_id")
    job = get_job(job_id) if job_id else None
    if not job and thread_id:
        init_db()
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE thread_id = ? ORDER BY updated_at DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
            if row:
                job = _row_to_job(row)

    if not job:
        return {"ok": False, "error": "Matching job not found"}

    result = {
        "thread_id": thread_id or job.get("thread_id", ""),
        "link": payload.get("link") or job.get("thread_link", ""),
        "status": payload.get("status", "completed"),
        "exit_code": payload.get("exit_code", 0),
        "output": payload.get("output"),
        "reply": payload.get("reply") or payload.get("summary") or "",
        "stderr": payload.get("error") or "",
    }
    await _handle_turn_result(job["id"], result)
    return {"ok": True, "job": get_job(job["id"])}


async def poll_active_jobs() -> int:
    """60-second recovery loop: reconcile active jobs without a live local watcher via `t3 thread show`.

    Ensures backend restarts never lose track of running T3 sessions.
    """
    init_db()
    reconciled = 0
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE state IN (?, ?, ?)",
            (STATE_RUNNING, STATE_DISPATCHED_TO_PUBLISH, STATE_QUEUED),
        ).fetchall()

    for row in rows:
        job = _row_to_job(row)
        job_id = job["id"]
        # Skip if a live local `--wait` task is actively watching it
        watcher = _watchers.get(job_id)
        if watcher and not watcher.done():
            continue

        thread_id = job.get("thread_id")
        if not thread_id:
            # Try to discover the thread by title in the project if backend crashed before thread_id saved
            try:
                threads = await t3_bridge.list_threads(job["project_id"])
                for t in threads:
                    if t.get("title") == job["title"]:
                        thread_id = t.get("threadId", "")
                        if thread_id:
                            update_job(
                                job_id,
                                thread_id=thread_id,
                                thread_link=t.get("link", ""),
                                event_type="recovered_thread_id",
                                event_detail=f"Matched thread {thread_id}",
                            )
                            break
            except Exception as exc:
                logger.debug("Recovery list_threads failed for %s: %s", job_id, exc)
                continue

        if not thread_id:
            continue

        try:
            info = await t3_bridge.show_thread(thread_id, messages=5)
        except Exception as exc:
            logger.debug("Recovery show_thread failed for %s (%s): %s", job_id, thread_id, exc)
            continue

        t_status = (info.get("status") or "").lower()
        if t_status in {"running", "preparing", "queued", "starting"}:
            continue

        last_assistant = ""
        for m in reversed(info.get("messages", [])):
            if m.get("role") == "assistant" and m.get("text"):
                last_assistant = m["text"]
                break

        if info.get("pending_request_count", 0) > 0 or t_status == "waiting":
            mapped_status = "waiting_for_answer"
            exit_code = 2
        elif t_status in {"completed", "idle"}:
            mapped_status = "completed"
            exit_code = 0
        else:
            mapped_status = "failed"
            exit_code = 1

        reconciled += 1
        await _handle_turn_result(
            job_id,
            {
                "thread_id": thread_id,
                "link": info.get("link", ""),
                "status": mapped_status,
                "exit_code": exit_code,
                "output": None,
                "reply": last_assistant,
                "stderr": str(info.get("error") or ""),
            },
        )
    return reconciled


async def shutdown() -> None:
    """Cancel local watcher tasks cleanly on FastAPI shutdown (T3 threads keep running)."""
    for job_id, task in list(_watchers.items()):
        if not task.done():
            task.cancel()
    _watchers.clear()
