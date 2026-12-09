"""ATLAS v4 — Proactive interrupt scheduler.

Background asyncio loop that periodically checks:
  - Unread Gmail (every 5 min)
  - Next-hour calendar events (every 5 min)
  - Vault priority changes (via watcher — instant)

Generates interrupt items and pushes them via the WebSocket manager.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from services.agent_registry import registry

logger = logging.getLogger("atlas.scheduler")

IST = timezone(timedelta(hours=5, minutes=30))

# ─── State ───
_task: Optional[asyncio.Task] = None
_orch_task: Optional[asyncio.Task] = None
_ws_manager = None  # Set by start() — avoids circular import

# Check interval in seconds
CHECK_INTERVAL = 300   # 5 minutes — gmail/calendar
INTEL_INTERVAL = 900   # 15 minutes — intel scan
ORCH_POLL_INTERVAL = 20  # 20 seconds — T3 orchestrator completion polling & morning dispatch
_last_intel: float = 0.0

# Track what we've already surfaced to avoid duplicates
_seen_email_ids: set[str] = set()
_alerted_event_ids: set[str] = set()


async def start(ws_manager):
    """Start the scheduler background loop.

    Args:
        ws_manager: WebSocket connection manager with a broadcast(data) method.
    """
    global _task, _orch_task, _ws_manager
    _ws_manager = ws_manager

    if _task and not _task.done():
        logger.warning("Scheduler already running")
        return

    _task = asyncio.create_task(_loop())
    _orch_task = asyncio.create_task(_orchestrator_loop())
    logger.info(
        "Proactive scheduler started (interval=%ds, orch_poll=%ds)",
        CHECK_INTERVAL,
        ORCH_POLL_INTERVAL,
    )


async def stop():
    """Stop the scheduler."""
    global _task, _orch_task
    for t in (_task, _orch_task):
        if t and not t.done():
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
    _task = None
    _orch_task = None
    logger.info("Proactive scheduler stopped")


async def _orchestrator_loop():
    """60-second loop for T3 orchestrator crash-recovery polling and 08:00 IST / 11:30 JST morning dispatch."""
    await asyncio.sleep(15)
    while True:
        try:
            from services import orchestrator
            reconciled = await orchestrator.poll_active_jobs()
            if reconciled:
                logger.info("Orchestrator recovery polled %d job(s)", reconciled)

            # Morning Dispatch Hook at >= 08:00 IST / 11:30 JST (locked to once per date in SQLite)
            now_ist = datetime.now(IST)
            if now_ist.hour >= 8:
                res = await orchestrator.run_morning_dispatch(force=False)
                if not res.get("skipped") and res.get("dispatched_count", 0) > 0:
                    logger.info("Morning dispatch launched %d job(s)", res["dispatched_count"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Orchestrator recovery poll error: %s", exc)
        await asyncio.sleep(ORCH_POLL_INTERVAL)


async def _loop():
    """Main scheduler loop."""
    global _last_intel

    # Initial delay to let services warm up
    await asyncio.sleep(10)

    while True:
        try:
            await _check_gmail()
        except Exception as e:
            logger.debug("Gmail check skipped: %s", e)
            registry.update("mail", state="standby", sub="auth needed")

        try:
            await _check_calendar()
        except Exception as e:
            logger.debug("Calendar check skipped: %s", e)
            registry.update("cal", state="standby", sub="auth needed")

        # Intel scan every INTEL_INTERVAL
        if time.time() - _last_intel >= INTEL_INTERVAL:
            _last_intel = time.time()
            try:
                from services import intel_scanner
                await intel_scanner.run_scan()
            except Exception as e:
                logger.warning("Intel scan failed: %s", e)
                registry.update("intel", state="standby", detail="SCAN FAILED",
                                sub="retry in 15m")

        await asyncio.sleep(CHECK_INTERVAL)


async def _check_gmail():
    """Check for new unread emails and push interrupts."""
    from services.google_auth import is_authenticated
    if not await asyncio.to_thread(is_authenticated):
        raise RuntimeError("Google OAuth token expired or missing")
    from services.gmail_client import list_unread

    unreads = await list_unread(max_results=10)
    new_items = []

    for email in unreads:
        msg_id = email.get("id", "")
        if msg_id and msg_id not in _seen_email_ids:
            _seen_email_ids.add(msg_id)
            new_items.append({
                "type": "email",
                "id": msg_id,
                "title": email.get("subject", "(no subject)"),
                "subtitle": email.get("from", "Unknown"),
                "timestamp": email.get("date", ""),
                "priority": "normal",
            })

    now_str = datetime.now(IST).strftime("%H:%M")
    registry.update(
        "mail", state="online",
        detail=f"{len(unreads)} unread",
        sub=f"sync · {now_str}",
        stats=[["UNREAD", str(len(unreads))], ["NEW", str(len(new_items))],
               ["LAST SYNC", now_str]],
        line=(f"{len(new_items)} new unread surfaced" if new_items
              else f"Inbox checked · {len(unreads)} unread"),
    )

    if new_items and _ws_manager:
        for item in new_items:
            await _ws_manager.broadcast({
                "event": "interrupt",
                "data": item,
            })
        logger.info("Pushed %d new email interrupts", len(new_items))


async def _check_calendar():
    """Check for events starting in the next hour and push reminders."""
    from services.google_auth import is_authenticated
    if not await asyncio.to_thread(is_authenticated):
        raise RuntimeError("Google OAuth token expired or missing")
    from services.calendar_client import get_today_events

    events = await get_today_events()
    now = datetime.now(timezone.utc)
    one_hour = now + timedelta(hours=1)

    # Next upcoming event today (for the node card)
    next_label = "—"
    for event in events:
        try:
            start_dt = datetime.fromisoformat(event.get("start", "").replace("Z", "+00:00"))
        except (ValueError, TypeError):
            continue
        if start_dt > now:
            next_label = start_dt.astimezone(IST).strftime("%H:%M")
            break

    registry.update(
        "cal", state="online",
        detail=f"{len(events)} events today",
        sub=f"next · {next_label}",
        stats=[["TODAY", f"{len(events)} events"], ["NEXT", next_label],
               ["CHECKED", datetime.now(IST).strftime('%H:%M')]],
        line=f"Calendar checked · {len(events)} events today",
    )

    for event in events:
        event_id = event.get("id", "")
        if event_id in _alerted_event_ids:
            continue

        # Parse event start time
        start_str = event.get("start", "")
        if not start_str:
            continue

        try:
            start_dt = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            continue

        # Alert if event starts within the next hour
        if now <= start_dt <= one_hour:
            _alerted_event_ids.add(event_id)

            if _ws_manager:
                await _ws_manager.broadcast({
                    "event": "interrupt",
                    "data": {
                        "type": "calendar",
                        "id": event_id,
                        "title": event.get("summary", "(no title)"),
                        "subtitle": start_dt.strftime("%I:%M %p"),
                        "timestamp": start_str,
                        "priority": "high",
                    },
                })
                logger.info("Pushed calendar reminder: %s", event.get("summary", ""))


def reset_seen():
    """Reset seen items — useful for daily rollover."""
    global _seen_email_ids, _alerted_event_ids
    _seen_email_ids.clear()
    _alerted_event_ids.clear()
    logger.info("Scheduler seen-items reset")
