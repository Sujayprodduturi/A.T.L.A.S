"""ATLAS v4 — Proactive interrupt scheduler.

Background asyncio loop that periodically checks:
  - Unread Gmail (every 5 min)
  - Next-hour calendar events (every 5 min)
  - Vault priority changes (via watcher — instant)

Generates interrupt items and pushes them via the WebSocket manager.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger("atlas.scheduler")

# ─── State ───
_task: Optional[asyncio.Task] = None
_ws_manager = None  # Set by start() — avoids circular import

# Check interval in seconds
CHECK_INTERVAL = 300  # 5 minutes

# Track what we've already surfaced to avoid duplicates
_seen_email_ids: set[str] = set()
_alerted_event_ids: set[str] = set()


async def start(ws_manager):
    """Start the scheduler background loop.

    Args:
        ws_manager: WebSocket connection manager with a broadcast(data) method.
    """
    global _task, _ws_manager
    _ws_manager = ws_manager

    if _task and not _task.done():
        logger.warning("Scheduler already running")
        return

    _task = asyncio.create_task(_loop())
    logger.info("Proactive scheduler started (interval=%ds)", CHECK_INTERVAL)


async def stop():
    """Stop the scheduler."""
    global _task
    if _task and not _task.done():
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    _task = None
    logger.info("Proactive scheduler stopped")


async def _loop():
    """Main scheduler loop."""
    # Initial delay to let services warm up
    await asyncio.sleep(10)

    while True:
        try:
            await _check_gmail()
        except Exception as e:
            logger.debug("Gmail check skipped: %s", e)

        try:
            await _check_calendar()
        except Exception as e:
            logger.debug("Calendar check skipped: %s", e)

        await asyncio.sleep(CHECK_INTERVAL)


async def _check_gmail():
    """Check for new unread emails and push interrupts."""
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

    if new_items and _ws_manager:
        for item in new_items:
            await _ws_manager.broadcast({
                "event": "interrupt",
                "data": item,
            })
        logger.info("Pushed %d new email interrupts", len(new_items))


async def _check_calendar():
    """Check for events starting in the next hour and push reminders."""
    from services.calendar_client import get_today_events

    events = await get_today_events()
    now = datetime.now(timezone.utc)
    one_hour = now + timedelta(hours=1)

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
