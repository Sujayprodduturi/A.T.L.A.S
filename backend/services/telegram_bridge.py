"""ATLAS vNext — Telegram Bot bridge for mobile video review & 1-tap approvals.

When TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are configured in .env:
  - Pushes rendered `.mp4` Shorts/Reels (<= 49 MB) or text summaries to Sujay's
    Telegram chat with inline Approve / Request Changes / Cancel buttons whenever
    an orchestrator job reaches `awaiting_sujay`.
  - Runs a lightweight async `getUpdates` long-poller so tapping a button or
    replying with revision feedback on iPhone immediately drives `orchestrator`.
  - Gracefully no-ops when credentials are not configured.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Optional

import httpx

import config

logger = logging.getLogger("atlas.telegram")

MAX_TELEGRAM_VIDEO_BYTES = 49 * 1024 * 1024  # 49 MB safety margin under Telegram's 50 MB limit
_poll_task: Optional[asyncio.Task] = None
_last_update_id: int = 0
_pending_revision_job: dict[str, str] = {}  # chat_id -> job_id awaiting text feedback


def is_configured() -> bool:
    return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)


def _api_url(method: str) -> str:
    return f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/{method}"


def _find_video_artifact(job: dict[str, Any]) -> Optional[Path]:
    wo = job.get("worker_output") or {}
    paths = wo.get("artifact_paths") or []
    for raw in paths:
        try:
            p = Path(str(raw))
            if p.exists() and p.is_file() and p.suffix.lower() in {".mp4", ".mov", ".webm"}:
                return p
        except Exception:
            continue
    return None


def _build_approval_keyboard(job_id: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Approve & Schedule", "callback_data": f"approve:{job_id}"},
                {"text": "✏️ Request Changes", "callback_data": f"revise:{job_id}"},
            ],
            [
                {"text": "❌ Cancel Job", "callback_data": f"cancel:{job_id}"},
            ],
        ]
    }


def _format_caption(job: dict[str, Any], reason: str = "") -> str:
    wo = job.get("worker_output") or {}
    wf = (job.get("workflow") or "studio").upper()
    title = job.get("title") or job.get("id")
    verdict = wo.get("video_reviewer_verdict") or job.get("qa_verdict") or "—"
    slot = wo.get("proposed_publish_at_ist") or "Next approved window"
    summary = wo.get("summary") or reason or job.get("qa_notes") or ""
    lines = [
        f"🎬 ATLAS Review Needed · {wf}",
        f"{title}",
        f"ID: {job['id']} · QA: {verdict} · Rev {job.get('revision_count', 0)}/{job.get('max_revisions', 3)}",
        f"Slot: {slot}",
    ]
    if summary:
        lines.append(f"\n{summary[:500]}")
    if wo.get("preview_url"):
        lines.append(f"\nPreview: {wo['preview_url']}")
    text = "\n".join(lines)
    return text[:1000]  # Telegram video caption cap is 1024 chars


async def send_approval_request(job: dict[str, Any], reason: str = "") -> bool:
    """Send an approval request (with inline `.mp4` video if available) to Sujay's Telegram."""
    if not is_configured():
        return False

    chat_id = str(config.TELEGRAM_CHAT_ID)
    caption = _format_caption(job, reason=reason)
    keyboard = _build_approval_keyboard(job["id"])
    video_path = _find_video_artifact(job)

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            if video_path and video_path.stat().st_size <= MAX_TELEGRAM_VIDEO_BYTES:
                with video_path.open("rb") as f:
                    resp = await client.post(
                        _api_url("sendVideo"),
                        data={
                            "chat_id": chat_id,
                            "caption": caption,
                            "supports_streaming": "true",
                            "reply_markup": json.dumps(keyboard),
                        },
                        files={"video": (video_path.name, f, "video/mp4")},
                    )
            else:
                extra = ""
                if video_path:
                    extra = f"\n\n(Video is >49 MB — watch inline in ATLAS HUD: {video_path.name})"
                resp = await client.post(
                    _api_url("sendMessage"),
                    json={
                        "chat_id": chat_id,
                        "text": (caption + extra)[:4000],
                        "reply_markup": keyboard,
                    },
                )
            if resp.status_code == 200 and resp.json().get("ok"):
                logger.info("Sent Telegram review for %s (video=%s)", job["id"], bool(video_path))
                return True
            logger.warning("Telegram send failed (%d): %s", resp.status_code, resp.text[:300])
            return False
    except Exception as exc:
        logger.warning("Telegram send error for %s: %s", job["id"], exc)
        return False


async def send_notice(text: str) -> bool:
    """Send a plain notification message to Sujay's Telegram chat."""
    if not is_configured():
        return False
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                _api_url("sendMessage"),
                json={"chat_id": str(config.TELEGRAM_CHAT_ID), "text": text[:4000]},
            )
            return resp.status_code == 200 and bool(resp.json().get("ok"))
    except Exception as exc:
        logger.debug("Telegram notice failed: %s", exc)
        return False


async def _answer_callback(client: httpx.AsyncClient, callback_id: str, text: str) -> None:
    try:
        await client.post(
            _api_url("answerCallbackQuery"),
            json={"callback_query_id": callback_id, "text": text[:180]},
        )
    except Exception:
        pass


async def _handle_update(client: httpx.AsyncClient, upd: dict[str, Any]) -> None:
    from services import orchestrator

    allowed_chat = str(config.TELEGRAM_CHAT_ID)

    # 1. Inline button tap
    cb = upd.get("callback_query")
    if cb:
        chat_id = str((cb.get("message") or {}).get("chat", {}).get("id", ""))
        if chat_id != allowed_chat:
            return
        data = str(cb.get("data") or "")
        cb_id = str(cb.get("id") or "")
        if ":" not in data:
            return
        action, job_id = data.split(":", 1)
        try:
            if action == "approve":
                job = await orchestrator.approve_job(job_id, note="Approved via Telegram")
                await _answer_callback(client, cb_id, f"Approved {job_id}!")
                await send_notice(f"✅ Approved & dispatched publish order for {job['title']} ({job_id}).")
            elif action == "revise":
                _pending_revision_job[chat_id] = job_id
                await _answer_callback(client, cb_id, "Send your revision note now.")
                await send_notice(f"✏️ Reply with your revision instructions for {job_id}:")
            elif action == "cancel":
                await orchestrator.cancel_job(job_id, reason="Cancelled via Telegram")
                await _answer_callback(client, cb_id, f"Cancelled {job_id}.")
                await send_notice(f"❌ Cancelled job {job_id}.")
        except Exception as exc:
            await _answer_callback(client, cb_id, f"Error: {exc}")
        return

    # 2. Text reply (either revision feedback or /status)
    msg = upd.get("message")
    if msg:
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if chat_id != allowed_chat:
            return
        text = str(msg.get("text") or "").strip()
        if not text:
            return
        if text.lower().startswith("/status"):
            jobs = orchestrator.list_jobs(limit=6)
            if not jobs:
                await send_notice("ATLAS Studio: no jobs in queue.")
            else:
                lines = ["📊 ATLAS Studio Queue:"]
                for j in jobs:
                    lines.append(f"• {j['workflow']} [{j['state']}] — {j['title'][:45]} ({j['id']})")
                await send_notice("\n".join(lines))
            return

        if chat_id in _pending_revision_job:
            job_id = _pending_revision_job.pop(chat_id)
            try:
                await orchestrator.revise_job(job_id, text, by_supervisor=False)
                await send_notice(f"🔄 Sent your revision to {job_id}. I'll ping you once it re-renders.")
            except Exception as exc:
                await send_notice(f"⚠️ Could not send revision to {job_id}: {exc}")


async def _poll_loop() -> None:
    global _last_update_id
    logger.info("Telegram bot polling started")
    while True:
        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                resp = await client.get(
                    _api_url("getUpdates"),
                    params={"offset": _last_update_id + 1, "timeout": 25},
                )
                if resp.status_code == 200:
                    payload = resp.json()
                    for upd in payload.get("result", []):
                        uid = int(upd.get("update_id", 0))
                        if uid > _last_update_id:
                            _last_update_id = uid
                        await _handle_update(client, upd)
                else:
                    await asyncio.sleep(5)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Telegram poll error: %s", exc)
            await asyncio.sleep(10)


async def start_polling() -> None:
    global _poll_task
    if not is_configured():
        logger.info("Telegram bot not configured (set TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID in .env to enable)")
        return
    if _poll_task and not _poll_task.done():
        return
    _poll_task = asyncio.create_task(_poll_loop(), name="atlas-telegram-poller")


async def stop_polling() -> None:
    global _poll_task
    if _poll_task and not _poll_task.done():
        _poll_task.cancel()
        try:
            await _poll_task
        except asyncio.CancelledError:
            pass
    _poll_task = None
