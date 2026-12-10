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
import base64
from contextlib import contextmanager
import json
import logging
import sqlite3
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from config import (
    CONTENT_EVAL_BRIEFS_PATH,
    ORCHESTRATOR_DB,
    T3_DEFAULT_MODEL,
    T3_DEFAULT_PROVIDER,
    T3_DEFAULT_THOUGHT_LEVEL,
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

# Optional Phase 2 QA supervisor callback (defaults to `_default_qa_supervisor`):
# async def supervisor(job: dict, worker_result: dict) -> dict
_qa_supervisor: Optional[Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]] = None
_qa_supervisor_custom: bool = False


def attach_ws(ws_manager) -> None:
    global _ws_manager
    _ws_manager = ws_manager


def set_qa_supervisor(
    fn: Optional[Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]]
) -> None:
    global _qa_supervisor, _qa_supervisor_custom
    _qa_supervisor = fn
    _qa_supervisor_custom = fn is not None


def set_db_path(path: Optional[Path]) -> None:
    """Override SQLite DB path (primarily for unit tests)."""
    global _db_path_override
    _db_path_override = path


def get_db_path() -> Path:
    return _db_path_override or ORCHESTRATOR_DB


@contextmanager
def _connect():
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _register_watcher(job_id: str, task: asyncio.Task) -> None:
    """Track the latest watcher task for `job_id`, removing only if still current."""
    _watchers[job_id] = task

    def _cleanup(done_task: asyncio.Task) -> None:
        if _watchers.get(job_id) is done_task:
            _watchers.pop(job_id, None)

    task.add_done_callback(_cleanup)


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
        # Safe additive migrations for existing jobs.db
        for alter in (
            "ALTER TABLE jobs ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE jobs ADD COLUMN last_seen_run_id TEXT DEFAULT ''",
        ):
            try:
                conn.execute(alter)
            except sqlite3.OperationalError:
                pass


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
    include_dismissed: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    init_db()
    clauses: list[str] = []
    params: list[Any] = []
    if not include_dismissed:
        clauses.append("COALESCE(dismissed, 0) = 0")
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


async def dismiss_job(job_id: str) -> dict[str, Any]:
    """Hide a finished/past job from the STUDIO tab list (persisted in SQLite)."""
    job = get_job(job_id)
    if not job:
        raise KeyError(f"Job not found: {job_id}")
    updated = update_job(
        job_id,
        dismissed=1,
        event_type="dismissed",
        event_detail="Removed from STUDIO list by user",
    )
    assert updated is not None
    await _broadcast("job_updated", updated)
    return updated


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
        _register_watcher(job_id, task)

    return job


POLL_WATCH_INTERVAL_SECONDS = 20.0


async def _poll_thread_until_done(
    job_id: str,
    thread_id: str,
    *,
    previous_run_id: str = "",
    poll_interval: float = POLL_WATCH_INTERVAL_SECONDS,
) -> dict[str, Any]:
    """Poll `t3 thread show` every `poll_interval` seconds until the turn completes."""
    saw_new_run = not previous_run_id
    while True:
        current = get_job(job_id)
        if not current or current["state"] == STATE_CANCELLED:
            return {"thread_id": thread_id, "status": "cancelled", "exit_code": 0, "reply": "", "output": None, "stderr": ""}

        try:
            info = await t3_bridge.show_thread(thread_id, messages=5)
        except Exception as exc:
            logger.debug("Poll show_thread transient error for %s (%s): %s", job_id, thread_id, exc)
            await asyncio.sleep(poll_interval)
            continue

        t_status = (info.get("status") or "").lower()
        latest_run = str(info.get("latest_run_id") or "")
        if previous_run_id and latest_run and latest_run != previous_run_id:
            saw_new_run = True

        # Keep polling while running, or before a follow-up turn's new run has appeared
        if t_status in {"running", "preparing", "queued", "starting"} or (previous_run_id and not saw_new_run):
            await asyncio.sleep(poll_interval)
            continue

        if latest_run:
            update_job(job_id, last_seen_run_id=latest_run)

        last_assistant = ""
        for m in reversed(info.get("messages", [])):
            if m.get("role") == "assistant" and m.get("text"):
                last_assistant = m["text"]
                break

        if info.get("pending_request_count", 0) > 0 or t_status == "waiting":
            mapped_status, exit_code = "waiting_for_answer", 2
        elif t_status in {"completed", "idle"}:
            mapped_status, exit_code = "completed", 0
        else:
            mapped_status, exit_code = "failed", 1

        return {
            "thread_id": thread_id,
            "link": info.get("link", ""),
            "status": mapped_status,
            "exit_code": exit_code,
            "output": None,
            "reply": last_assistant,
            "stderr": str(info.get("error") or ""),
        }


async def _run_and_watch_job(
    job_id: str,
    options: Optional[dict[str, str]] = None,
) -> None:
    """Launch the T3 thread without `--wait` so `thread_id` is persisted immediately, then poll until done."""
    job = update_job(job_id, state=STATE_RUNNING, event_type="running", event_detail="Starting T3 thread")
    if not job:
        return
    await _broadcast("job_updated", job)

    effective_options = dict(options) if options else {}
    if (
        not effective_options
        and (job["provider"] or "") == "antigravity"
        and (job["model"] or "") == "gemini-4-neon"
        and T3_DEFAULT_THOUGHT_LEVEL
    ):
        effective_options["thought_level"] = T3_DEFAULT_THOUGHT_LEVEL

    schema_path = WORKER_OUTPUT_SCHEMA_PATH if job["use_output_schema"] else None
    try:
        result = await t3_bridge.start_thread(
            project=job["project_id"],
            message=job["prompt"],
            title=job["title"],
            provider=job["provider"] or None,
            model=job["model"] or None,
            options=effective_options or None,
            output_schema_path=schema_path,
            wait=False,
        )
    except t3_bridge.T3BridgeTimeoutError as exc:
        logger.warning("Job %s start timed out; handing off to poller: %s", job_id, exc)
        handover = update_job(
            job_id,
            state=STATE_RUNNING,
            event_type="wait_timeout_handover",
            event_detail=f"{exc} — recovery poller will track completion",
        )
        if handover:
            await _broadcast("job_updated", handover)
        return
    except Exception as exc:
        logger.exception("Job %s failed to start", job_id)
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

    # Persist thread_id + link immediately (~2s after dispatch) so it can never be orphaned
    tid = result.get("thread_id") or ""
    link = result.get("link") or ""
    if tid:
        updated = update_job(
            job_id,
            thread_id=tid,
            thread_link=link,
            event_type="thread_started",
            event_detail=f"thread_id={tid}",
        )
        if updated:
            await _broadcast("job_updated", updated)

    # If start_thread returned 'started' (live wait=False), poll `show_thread` every 20s until done
    if result.get("status") == "started" and tid:
        await asyncio.sleep(5.0)
        result = await _poll_thread_until_done(job_id, tid)
        if result.get("status") == "cancelled":
            return

    await _handle_turn_result(job_id, result)


async def _send_and_watch_job(
    job_id: str,
    message: str,
    *,
    is_publish_order: bool = False,
) -> None:
    """Send a follow-up message (revision or publish order) to an existing T3 thread and poll until done."""
    job = get_job(job_id)
    if not job or not job.get("thread_id"):
        logger.warning("Cannot send message to job %s: missing thread_id", job_id)
        return

    prev_run_id = str(job.get("last_seen_run_id") or "")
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
            wait=False,
        )
    except t3_bridge.T3BridgeTimeoutError as exc:
        logger.warning("Job %s follow-up timed out; handing off to poller: %s", job_id, exc)
        handover = update_job(
            job_id,
            state=next_state,
            event_type="wait_timeout_handover",
            event_detail=f"{exc} — recovery poller will track completion",
        )
        if handover:
            await _broadcast("job_updated", handover)
        return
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

    if result.get("status") == "sent":
        await asyncio.sleep(5.0)
        result = await _poll_thread_until_done(
            job_id,
            job["thread_id"],
            previous_run_id=prev_run_id,
        )
        if result.get("status") == "cancelled":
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

    # Run QA supervisor + Tiered Publish Gate for content workflows
    if job["workflow"] in {"twist-mechanics", "mic-respawn", "grain"}:
        supervisor_fn = _qa_supervisor if _qa_supervisor_custom else _default_qa_supervisor
        if supervisor_fn is not None:
            await supervisor_fn(job, result)
            return

    # Default completion path (dry-run / custom jobs without QA supervisor)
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
    _register_watcher(job_id, task)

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
    _register_watcher(job_id, task)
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


async def adopt_thread(
    *,
    thread_id: str,
    workflow: str = "custom",
    project: str = "content",
    title: Optional[str] = None,
    use_output_schema: Optional[bool] = None,
    max_revisions: int = 3,
) -> dict[str, Any]:
    """Attach an existing manually-started T3 thread to ATLAS for continuous monitoring & QA.

    Opt-in only: threads call `POST /orchestrator/adopt` when Sujay asks them to attach.
    Idempotent: if `thread_id` is already tracked, returns the existing job (reactivating if needed).
    """
    init_db()
    with _connect() as conn:
        existing = conn.execute(
            "SELECT * FROM jobs WHERE thread_id = ? ORDER BY updated_at DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
    if existing:
        job = _row_to_job(existing)
        if job.get("dismissed"):
            job = update_job(job["id"], dismissed=0, event_type="re_adopted", event_detail=f"Re-attached {thread_id}")
        assert job is not None
        return job

    # Fetch live metadata from T3 Code so title/link/status are accurate immediately
    info: dict[str, Any] = {}
    try:
        info = await t3_bridge.show_thread(thread_id, messages=3)
    except Exception as exc:
        logger.debug("adopt_thread show_thread preview failed for %s: %s", thread_id, exc)

    tpl = WORKFLOW_TEMPLATES.get(workflow, WORKFLOW_TEMPLATES["custom"])
    effective_project = project or tpl.get("project") or "content"
    project_id = resolve_project_id(effective_project)
    effective_schema = tpl["use_output_schema"] if use_output_schema is None else use_output_schema
    effective_title = title or info.get("title") or f"[Adopted:{workflow}] {thread_id[-12:]}"
    link = info.get("link") or ""
    t_status = (info.get("status") or "running").lower()
    initial_state = STATE_RUNNING
    job_id = f"job_{uuid.uuid4().hex[:8]}"
    now = _now_iso()

    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO jobs (
                id, project, project_id, workflow, title, prompt,
                thread_id, thread_link, state, revision_count, max_revisions,
                provider, model, use_output_schema, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, '', '', ?, ?, ?)
            """,
            (
                job_id,
                effective_project,
                project_id,
                workflow,
                effective_title,
                f"[Adopted external T3 thread {thread_id}]",
                thread_id,
                link,
                initial_state,
                max_revisions,
                1 if effective_schema else 0,
                now,
                now,
            ),
        )
        _record_event(conn, job_id, "adopted", f"Adopted external T3 thread {thread_id} (status={t_status})")

    job = get_job(job_id)
    assert job is not None
    await _broadcast("job_updated", job)

    # Start continuous watcher right away
    async def _watch_adopted() -> None:
        res = await _poll_thread_until_done(job_id, thread_id)
        if res.get("status") != "cancelled":
            await _handle_turn_result(job_id, res)

    task = asyncio.create_task(_watch_adopted(), name=f"atlas-orch-adopt-{job_id}")
    _register_watcher(job_id, task)
    return job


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
            "SELECT * FROM jobs WHERE state IN (?, ?, ?, ?)",
            (STATE_RUNNING, STATE_DISPATCHED_TO_PUBLISH, STATE_QUEUED, STATE_INSPECTING),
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
        # If ATLAS restarted while waiting on a final publish order that has now completed,
        # mark it scheduled_or_published directly instead of re-running QA.
        if job["state"] == STATE_DISPATCHED_TO_PUBLISH and mapped_status == "completed":
            pub_result = {
                "thread_id": thread_id,
                "link": info.get("link", ""),
                "status": mapped_status,
                "exit_code": exit_code,
                "output": None,
                "reply": last_assistant,
                "stderr": str(info.get("error") or ""),
            }
            worker_out = _extract_worker_output(pub_result) or job.get("worker_output")
            done_job = update_job(
                job_id,
                state=STATE_SCHEDULED_OR_PUBLISHED,
                last_reply=last_assistant[:4000],
                worker_output=worker_out,
                event_type="scheduled_or_published",
                event_detail="Recovered completed publish/schedule order after restart",
            )
            if done_job:
                await _broadcast("job_completed", done_job)
            continue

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


# ═══════════════════════════════════════════════════════════
# PHASE 2 — SONNET 5 QA SUPERVISOR & TIERED PUBLISH GATE
# ═══════════════════════════════════════════════════════════

REQUIRED_WORKER_OUTPUT_FIELDS = (
    "channel",
    "workflow_stage",
    "title",
    "artifact_paths",
    "preview_url",
    "video_reviewer_verdict",
    "campaign_budget_verified",
    "copyright_status",
    "risk_flags",
    "recommended_action",
    "proposed_publish_at_ist",
    "summary",
)


def validate_worker_output(worker_output: Optional[dict[str, Any]]) -> list[str]:
    """Return a list of schema/contract violations for `worker-output-schema.json`."""
    if not isinstance(worker_output, dict):
        return ["Missing structured JSON output matching worker-output-schema.json."]
    missing = [k for k in REQUIRED_WORKER_OUTPUT_FIELDS if k not in worker_output]
    if missing:
        return [f"Missing required worker output fields: {', '.join(missing)}"]
    return []


INTERMEDIATE_STAGES = {"script", "storyboard", "frames"}


def evaluate_publish_gate(
    job: dict[str, Any],
    worker_output: dict[str, Any],
    *,
    qa_needs_sujay: bool = False,
) -> tuple[str, str]:
    """Apply the autonomous Opus 5.5 Publish Gate rules.

    Returns:
        ("auto_advance", reason) for clean intermediate production stages (script/storyboard/frames),
            including routine RunPod GPU spend.
        ("auto_schedule", reason) for clean final renders where Opus 5.5 QA approves without
            requiring Sujay's final sign-off.
        ("escalate_to_sujay", reason) when Opus 5.5 requests Sujay see the final upload before
            publishing, or on copyright flags, blocked stage, failed reviewer, or unverified budget.
    """
    channel = (worker_output.get("channel") or job.get("workflow") or "").strip().lower()
    verdict = (worker_output.get("video_reviewer_verdict") or "").strip().upper()
    budget_ok = bool(worker_output.get("campaign_budget_verified", False))
    copyright_status = (worker_output.get("copyright_status") or "").strip().lower()
    stage = (worker_output.get("workflow_stage") or "").strip().lower()

    if verdict != "PASS":
        return ("escalate_to_sujay", f"video_reviewer_verdict is {verdict!r}, not PASS")
    if stage == "blocked":
        return ("escalate_to_sujay", "Worker reported workflow_stage=blocked")
    if copyright_status == "flagged":
        return ("escalate_to_sujay", "Copyright / Content ID flagged")
    if channel == "mic-respawn" and not budget_ok:
        return ("escalate_to_sujay", "Mic Respawn campaign_budget_verified is False")

    # Intermediate production stages (script / storyboard / frames) auto-advance on QA PASS
    if stage in INTERMEDIATE_STAGES:
        if qa_needs_sujay:
            return ("escalate_to_sujay", f"Opus 5.5 QA flagged {stage} for Sujay review.")
        return (
            "auto_advance",
            f"Opus 5.5 QA + independent reviewer PASSED {channel} {stage}; auto-advancing to next gate (routine RunPod spend approved).",
        )

    # Final upload / render_ready stage
    if qa_needs_sujay:
        return ("escalate_to_sujay", f"Opus 5.5 QA requested Sujay review of final {channel} upload before publishing.")

    if channel == "mic-respawn":
        if copyright_status != "clean":
            return ("escalate_to_sujay", f"Mic Respawn copyright_status is {copyright_status!r} (must be 'clean')")
        return (
            "auto_schedule",
            "Routine Mic Respawn funded clip passed reviewer + Opus 5.5 QA, live budget > $0, copyright clean.",
        )

    if channel in {"twist-mechanics", "grain"}:
        return (
            "auto_schedule",
            f"Opus 5.5 QA + 5-stage independent reviewer PASSED {channel} final render; auto-scheduling.",
        )

    return ("escalate_to_sujay", f"Default human gate for channel={channel!r}")


_QA_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "qa_reviewer.md"


def _load_qa_system_prompt() -> str:
    try:
        if _QA_PROMPT_PATH.exists():
            return _QA_PROMPT_PATH.read_text(encoding="utf-8")
    except Exception as exc:
        logger.debug("Failed to load qa_reviewer.md: %s", exc)
    return (
        "You are ATLAS's Chief Executive Producer & Growth Director running on Claude Opus 5.5. "
        "Critique every visual frame, script, hook, pacing, and monetization rule rigorously. "
        'Respond ONLY with JSON: {"verdict":"PASS"|"REVISE"|"ESCALATE","needs_sujay_review":false,'
        '"notes":"...","revision_instructions":"..."}'
    )


def _sample_video_frames_sync(video_path: Path, max_frames: int = 5) -> list[tuple[str, bytes]]:
    """Extract evenly spaced JPEG frames (max 540px wide) from `video_path` via ffmpeg."""
    frames: list[tuple[str, bytes]] = []
    try:
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        duration = float((probe.stdout or "").strip() or "0")
    except Exception:
        duration = 0.0

    if duration <= 0.5:
        timestamps = [0.2]
    else:
        # Hook frame at 0.3s + evenly spaced beats through payoff
        fracs = [0.02, 0.25, 0.50, 0.75, 0.94][:max_frames]
        timestamps = [round(max(0.1, min(duration - 0.1, duration * f)), 2) for f in fracs]

    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, ts in enumerate(timestamps):
            out_jpg = Path(tmpdir) / f"frame_{idx}.jpg"
            try:
                proc = subprocess.run(
                    [
                        "ffmpeg", "-y", "-ss", str(ts), "-i", str(video_path),
                        "-frames:v", "1", "-vf", "scale='min(540,iw)':-2",
                        "-q:v", "5", str(out_jpg),
                    ],
                    capture_output=True,
                    timeout=15,
                )
                if proc.returncode == 0 and out_jpg.exists() and out_jpg.stat().st_size > 0:
                    frames.append((f"{video_path.name} @ {ts:.2f}s", out_jpg.read_bytes()))
            except Exception:
                continue
    return frames


async def _build_multimodal_qa_content(
    job: dict[str, Any],
    worker_output: Optional[dict[str, Any]],
    reply_text: str,
) -> list[dict[str, Any]]:
    """Build Anthropic multimodal content blocks: metadata + script excerpts + storyboard/video frames."""
    blocks: list[dict[str, Any]] = []
    metadata_text = json.dumps(
        {
            "job_id": job["id"],
            "workflow": job["workflow"],
            "title": job["title"],
            "revision_count": job["revision_count"],
            "max_revisions": job["max_revisions"],
            "worker_output": worker_output,
            "reply_excerpt": (reply_text or "")[:2000],
        },
        ensure_ascii=False,
    )
    blocks.append({"type": "text", "text": f"## Worker Submission Metadata\n{metadata_text}"})

    artifacts = (worker_output or {}).get("artifact_paths") or []
    image_blocks_added = 0
    max_total_images = 6

    # 1. Attach script / beat sheet / review markdown excerpts
    script_texts: list[str] = []
    for raw in artifacts:
        p = Path(str(raw))
        if p.suffix.lower() in {".md", ".txt"} and p.exists() and p.is_file():
            try:
                content = p.read_text(encoding="utf-8", errors="replace")[:2200]
                script_texts.append(f"### {p.name}\n{content}")
                if len(script_texts) >= 2:
                    break
            except Exception:
                continue
    if script_texts:
        blocks.append({"type": "text", "text": "## Attached Script / Review Docs\n" + "\n\n".join(script_texts)})

    # 2. Attach storyboard / cover images (.jpg / .png)
    for raw in artifacts:
        if image_blocks_added >= 2:
            break
        p = Path(str(raw))
        ext = p.suffix.lower()
        if ext in {".jpg", ".jpeg", ".png"} and p.exists() and p.is_file():
            try:
                if p.stat().st_size <= 3 * 1024 * 1024:
                    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                    media_type = "image/png" if ext == ".png" else "image/jpeg"
                    blocks.append({"type": "text", "text": f"Image artifact: {p.name}"})
                    blocks.append({
                        "type": "image",
                        "source": {"type": "base64", "media_type": media_type, "data": b64},
                    })
                    image_blocks_added += 1
            except Exception:
                continue

    # 3. Sample key video frames from the first rendered .mp4/.mov/.webm via ffmpeg
    remaining = max_total_images - image_blocks_added
    if remaining > 0:
        for raw in artifacts:
            p = Path(str(raw))
            if p.suffix.lower() in {".mp4", ".mov", ".webm"} and p.exists() and p.is_file():
                sampled = await asyncio.to_thread(_sample_video_frames_sync, p, min(5, remaining))
                for label, jpg_bytes in sampled:
                    blocks.append({"type": "text", "text": f"Video frame: {label}"})
                    blocks.append({
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": base64.b64encode(jpg_bytes).decode("ascii"),
                        },
                    })
                    image_blocks_added += 1
                break

    return blocks


async def _run_sonnet_qa(
    job: dict[str, Any],
    worker_output: Optional[dict[str, Any]],
    reply_text: str,
) -> dict[str, Any]:
    """Ask Opus 5.5 (`route='qa_supervisor'`) to visually & editorially critique deliverables.

    Loads `prompts/qa_reviewer.md` and attaches script excerpts, storyboard/cover images,
    and sampled video frames so ATLAS genuinely inspects what goes on your channels.
    All token usage is logged via `services.budget.tracker` inside `llm.complete`.
    """
    from services import llm

    system_prompt = _load_qa_system_prompt()
    content_blocks = await _build_multimodal_qa_content(job, worker_output, reply_text)

    try:
        resp = await llm.complete(
            messages=[{"role": "user", "content": content_blocks}],
            system=system_prompt,
            route="qa_supervisor",
            max_tokens=700,
        )
        raw_text = (resp.get("text") or "").strip()
        if "```" in raw_text:
            raw_text = raw_text.split("```", 2)[1]
            if raw_text.lstrip().startswith("json"):
                raw_text = raw_text.lstrip()[4:]
            raw_text = raw_text.strip()
        parsed = json.loads(raw_text)
        verdict = str(parsed.get("verdict", "ESCALATE")).upper()
        if verdict == "APPROVE":
            verdict = "PASS"
        if verdict not in {"PASS", "REVISE", "ESCALATE"}:
            verdict = "ESCALATE"
        return {
            "verdict": verdict,
            "needs_sujay_review": bool(parsed.get("needs_sujay_review", False)),
            "notes": str(parsed.get("notes", "")),
            "revision_instructions": str(parsed.get("revision_instructions", "")),
        }
    except Exception as exc:
        logger.warning("Opus QA supervisor fallback for %s: %s", job["id"], exc)
        if not worker_output:
            return {
                "verdict": "REVISE",
                "needs_sujay_review": False,
                "notes": "Missing structured worker JSON output.",
                "revision_instructions": "Return valid JSON matching C:\\Content\\plans\\worker-output-schema.json.",
            }
        if str(worker_output.get("video_reviewer_verdict", "")).upper() != "PASS":
            return {
                "verdict": "REVISE",
                "needs_sujay_review": False,
                "notes": "video_reviewer_verdict did not PASS.",
                "revision_instructions": (
                    f"Fix all video-reviewer issues noted in summary: {worker_output.get('summary', '')}"
                ),
            }
        return {
            "verdict": "PASS",
            "needs_sujay_review": False,
            "notes": "Deterministic fallback PASS (reviewer PASS).",
            "revision_instructions": "",
        }


async def _extract_worker_output_from_reply(
    job: dict[str, Any],
    reply_text: str,
) -> Optional[dict[str, Any]]:
    """Use Haiku 4.5 to parse structured `ContentWorkerOutput` from a recovered thread reply."""
    from services import llm

    system_prompt = (
        "Extract a structured ContentWorkerOutput JSON object from a Content Studio worker's final reply.\n"
        "Respond with ONLY valid JSON (no markdown fences) containing ALL 12 required keys:\n"
        "channel ('twist-mechanics'|'mic-respawn'|'grain'), "
        "workflow_stage ('script'|'storyboard'|'frames'|'render_ready'|'scheduled'|'published'|'blocked'), "
        "title (string), artifact_paths (string[] — extract any full Windows paths or .mp4/.png/.jpg filenames mentioned), "
        "preview_url (string), video_reviewer_verdict ('PASS'|'FAIL'), "
        "campaign_budget_verified (boolean), copyright_status ('clean'|'flagged'|'pending'|'not_applicable'), "
        "risk_flags (string[]), recommended_action ('auto_schedule'|'escalate_to_sujay'|'revise'), "
        "proposed_publish_at_ist (string), summary (string, 2-3 plain-English sentences)."
    )
    try:
        resp = await llm.complete(
            messages=[{"role": "user", "content": f"Workflow: {job['workflow']}\nTitle: {job['title']}\n\nWorker reply:\n{reply_text[:4000]}"}],
            system=system_prompt,
            route="intent_classifier",
            max_tokens=700,
            temperature=0.0,
        )
        raw = (resp.get("text") or "").strip()
        if "```" in raw:
            raw = raw.split("```", 2)[1]
            if raw.lstrip().startswith("json"):
                raw = raw.lstrip()[4:]
            raw = raw.strip()
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and not validate_worker_output(parsed):
            return parsed
    except Exception as exc:
        logger.debug("Reply structured extraction failed for %s: %s", job["id"], exc)
    return None


async def _escalate_job(job_id: str, verdict: str, notes: str) -> dict[str, Any]:
    escalated = update_job(
        job_id,
        state=STATE_AWAITING_SUJAY,
        qa_verdict=verdict,
        qa_notes=notes[:1000],
        event_type="awaiting_sujay",
        event_detail=notes[:500],
    )
    assert escalated is not None
    await _broadcast("approval_needed", escalated, extra={"reason": notes})
    try:
        from services import telegram_bridge
        asyncio.create_task(telegram_bridge.send_approval_request(escalated, reason=notes))
    except Exception as exc:
        logger.debug("Telegram push skipped: %s", exc)
    return escalated


async def _default_qa_supervisor(job: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Phase 2 QA Supervisor Loop + Tiered Publish Gate."""
    job_id = job["id"]
    worker_out = job.get("worker_output") or _extract_worker_output(result)
    reply_text = str(result.get("reply") or job.get("last_reply") or "")
    rev_count = int(job.get("revision_count", 0))
    max_revs = int(job.get("max_revisions", 3))

    # 1. Validate schema presence (if recovered via `t3 thread show`, reply markdown is
    # present even though `show` omits `t3_submit_output`; extract structured fields via LLM)
    schema_errors = validate_worker_output(worker_out)
    if schema_errors and reply_text and len(reply_text.strip()) > 80:
        extracted = await _extract_worker_output_from_reply(job, reply_text)
        if extracted:
            worker_out = extracted
            update_job(job_id, worker_output=worker_out, event_type="recovered_output_parsed", event_detail="Parsed structured output from thread reply")
            schema_errors = validate_worker_output(worker_out)

    if schema_errors:
        if rev_count < max_revs and job.get("thread_id"):
            feedback = " ".join(schema_errors) + " Please return the complete JSON payload."
            return await revise_job(job_id, feedback, by_supervisor=True)
        return await _escalate_job(
            job_id,
            "SCHEMA_FAIL",
            f"Max revisions ({rev_count}/{max_revs}) reached with schema errors: {'; '.join(schema_errors)}",
        )

    assert worker_out is not None
    reviewer_verdict = str(worker_out.get("video_reviewer_verdict", "")).upper()
    rec_action = str(worker_out.get("recommended_action", "")).lower()
    copyright_status = str(worker_out.get("copyright_status", "")).lower()
    stage = str(worker_out.get("workflow_stage", "")).lower()

    # 2. Hard human blockers — escalate immediately without burning revision loops
    if stage == "blocked" or copyright_status == "flagged":
        reason = (
            "Copyright / Content ID flagged — requires Sujay review."
            if copyright_status == "flagged"
            else f"Worker blocked: {worker_out.get('summary', '')}"
        )
        return await _escalate_job(job_id, "ESCALATE", reason)

    # 3. Failed video-reviewer or worker asked for revision
    if reviewer_verdict == "FAIL" or rec_action == "revise":
        if rev_count >= max_revs:
            return await _escalate_job(
                job_id,
                "MAX_REVISIONS",
                f"Reached max automated revisions ({rev_count}/{max_revs}) and video-reviewer still failed. Needs Sujay.",
            )
        qa = await _run_sonnet_qa(job, worker_out, reply_text)
        instructions = (
            qa.get("revision_instructions")
            or f"video_reviewer_verdict=FAIL. Address all issues in summary: {worker_out.get('summary', '')}"
        )
        return await revise_job(job_id, instructions, by_supervisor=True)

    # 4. Run Sonnet 5 QA review against channel standards
    qa = await _run_sonnet_qa(job, worker_out, reply_text)
    if qa["verdict"] == "REVISE":
        if rev_count >= max_revs:
            return await _escalate_job(
                job_id,
                "MAX_REVISIONS",
                f"Reached max automated revisions ({rev_count}/{max_revs}). QA notes: {qa['notes']}",
            )
        instructions = qa.get("revision_instructions") or qa.get("notes") or "Tighten quality to channel standard."
        return await revise_job(job_id, instructions, by_supervisor=True)

    if qa["verdict"] == "ESCALATE":
        return await _escalate_job(job_id, "ESCALATE", qa.get("notes") or "QA Supervisor escalated for Sujay review.")

    # 5. QA passed -> apply Opus 5.5 Autonomous Gate
    gate_decision, gate_reason = evaluate_publish_gate(
        job,
        worker_out,
        qa_needs_sujay=bool(qa.get("needs_sujay_review", False)),
    )
    if gate_decision == "auto_advance":
        order = (
            f"[ATLAS Opus 5.5 QA: APPROVED — Auto-Advance] {gate_reason}\n"
            f"Opus 5.5 notes: {qa.get('notes', '')}\n"
            "Proceed directly to the next production gate (including routine RunPod GPU spend if needed), "
            "run independent video-reviewer verification on the next deliverable, and submit updated ContentWorkerOutput JSON."
        )
        updated = update_job(
            job_id,
            state=STATE_RUNNING,
            qa_verdict="OPUS_APPROVED_STAGE",
            qa_notes=f"{qa.get('notes', '')} | {gate_reason}".strip(" |"),
            event_type="auto_advance_dispatched",
            event_detail=gate_reason,
        )
        assert updated is not None
        await _broadcast("job_updated", updated)
        task = asyncio.create_task(
            _send_and_watch_job(job_id, order, is_publish_order=False),
            name=f"atlas-orch-autoadv-{job_id}",
        )
        _register_watcher(job_id, task)
        return updated

    if gate_decision == "auto_schedule":
        slot = worker_out.get("proposed_publish_at_ist") or "18:30-23:30 IST / 22:00-03:00 JST (or 03:00-05:30 IST / 06:30-09:00 JST)"
        order = (
            f"[ATLAS Opus 5.5 Gate: APPROVED] {gate_reason}\n"
            f"Proceed to schedule/publish in the approved window ({slot}), "
            "post + pin the engagement opinion comment, log live URLs in channel logs, "
            "and return updated JSON."
        )
        updated = update_job(
            job_id,
            state=STATE_DISPATCHED_TO_PUBLISH,
            qa_verdict="AUTO_SCHEDULE",
            qa_notes=f"{qa.get('notes', '')} | {gate_reason}".strip(" |"),
            event_type="auto_schedule_dispatched",
            event_detail=gate_reason,
        )
        assert updated is not None
        await _broadcast("job_updated", updated)
        task = asyncio.create_task(
            _send_and_watch_job(job_id, order, is_publish_order=True),
            name=f"atlas-orch-autopub-{job_id}",
        )
        _register_watcher(job_id, task)
        return updated

    return await _escalate_job(
        job_id,
        "PASS_AWAITING_SUJAY",
        f"{qa.get('notes', '')} | {gate_reason}".strip(" |"),
    )


# ═══════════════════════════════════════════════════════════
# PHASE 3 — MORNING DISPATCH HOOK (08:00 IST / 11:30 JST)
# ═══════════════════════════════════════════════════════════


def _has_dispatched_for_date(date_str: str) -> bool:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT dispatch_date FROM dispatch_locks WHERE dispatch_date = ?",
            (date_str,),
        ).fetchone()
        return row is not None


def _record_dispatch_lock(date_str: str, source: str, job_ids: list[str]) -> None:
    init_db()
    with _connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO dispatch_locks (dispatch_date, source, dispatched_at, job_ids_json)
            VALUES (?, ?, ?, ?)
            """,
            (date_str, source, _now_iso(), json.dumps(job_ids)),
        )


def _brief_to_prompt(channel: str, entry: Any) -> Optional[tuple[str, str]]:
    """Convert a brief entry from latest-briefs.json into (title, prompt), or None if skipped."""
    if not entry:
        return None
    if isinstance(entry, str):
        if entry.strip().lower() in {"skip", "none", "off"}:
            return None
        return (f"[Morning Brief] {channel}", entry.strip())
    if isinstance(entry, dict):
        if (
            entry.get("skip") is True
            or entry.get("dispatch") is False
            or str(entry.get("action", "")).lower() == "skip"
        ):
            return None
        title = entry.get("title") or f"[Morning Brief] {channel}"
        prompt = (
            entry.get("prompt")
            or entry.get("brief")
            or entry.get("hook_and_density_brief")
            or json.dumps(entry, ensure_ascii=False, indent=2)
        )
        return (str(title)[:80], str(prompt))
    return None


async def run_morning_dispatch(
    *,
    briefs_path: Optional[Path] = None,
    force: bool = False,
) -> dict[str, Any]:
    """Read `latest-briefs.json` and dispatch today's queued Content Studio threads (max once/day)."""
    today_ist = datetime.now(IST).strftime("%Y-%m-%d")
    if not force and _has_dispatched_for_date(today_ist):
        return {"ok": True, "skipped": True, "reason": "already_dispatched_today", "date": today_ist}

    path = briefs_path or CONTENT_EVAL_BRIEFS_PATH
    if not path.exists():
        return {"ok": True, "skipped": True, "reason": "briefs_file_missing", "path": str(path)}

    # Guard: never burn the daily lock if T3 Code server (127.0.0.1:3773) is down/waking up
    if not force and not await t3_bridge.is_server_reachable():
        logger.warning("Morning dispatch deferred: T3 Code server unreachable at 127.0.0.1:3773 (will retry in 60s)")
        return {"ok": False, "skipped": True, "reason": "t3_server_unreachable", "date": today_ist}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to read %s: %s", path, exc)
        return {"ok": False, "error": f"Invalid JSON in {path}: {exc}"}

    # Support both nested `data["channels"][...]` (Nightly Content Eval format) and flat top-level keys
    channels_obj = data.get("channels") if isinstance(data.get("channels"), dict) else data
    dispatched_jobs: list[dict[str, Any]] = []

    # Twist Mechanics (1 daily Short)
    tm = _brief_to_prompt("twist-mechanics", channels_obj.get("twist_mechanics"))
    if tm:
        job = await dispatch_job(
            project="content",
            workflow="twist-mechanics",
            title=tm[0],
            message=tm[1],
        )
        dispatched_jobs.append(job)

    # Mic Respawn (N funded slots + optional 1 organic test)
    mr_raw = channels_obj.get("mic_respawn")
    if isinstance(mr_raw, dict) and isinstance(mr_raw.get("active_funded_priority_campaigns"), list):
        if mr_raw.get("dispatch", True) is not False:
            mr_prompt = (
                "Execute today's Mic Respawn funded clip slots from C:\\Content\\memory\\evals\\latest-briefs.json:\n"
                + json.dumps(mr_raw, ensure_ascii=False, indent=2)
            )
            job = await dispatch_job(
                project="content",
                workflow="mic-respawn",
                title=f"[Morning Brief] Mic Respawn ({today_ist})",
                message=mr_prompt,
            )
            dispatched_jobs.append(job)
    else:
        mr_entries = mr_raw if isinstance(mr_raw, list) else ([mr_raw] if mr_raw else [])
        for entry in mr_entries:
            mr = _brief_to_prompt("mic-respawn", entry)
            if mr:
                job = await dispatch_job(
                    project="content",
                    workflow="mic-respawn",
                    title=mr[0],
                    message=mr[1],
                )
                dispatched_jobs.append(job)

    # GRAIN (2-3 flagship editorial2d/flat2d Reels/week ONLY; skip on off-days)
    gr = _brief_to_prompt("grain", channels_obj.get("grain"))
    if gr:
        job = await dispatch_job(
            project="content",
            workflow="grain",
            title=gr[0],
            message=gr[1],
        )
        dispatched_jobs.append(job)

    job_ids = [j["id"] for j in dispatched_jobs]
    if job_ids:
        _record_dispatch_lock(today_ist, str(path), job_ids)
    logger.info("Morning dispatch (%s) spawned %d job(s): %s", today_ist, len(job_ids), job_ids)
    return {
        "ok": True,
        "skipped": False,
        "date": today_ist,
        "dispatched_count": len(job_ids),
        "job_ids": job_ids,
    }


