"""ATLAS v5 — Unified mark-done matcher.

Extends the tasks_file fuzzy matcher across all dismissible surfaces:
  - tasks   (delete line from 00 - Context/tasks.md)
  - emails  (mark read via Gmail API)
  - events  (dismiss from UI — doesn't touch the calendar)

Called from chat.py when intent == mark_done. Uses Haiku to pick the
single item the user's phrase refers to, then executes the right
action and returns a structured result so the streaming reply can
report the outcome accurately.
"""

import json
import logging
import re
from datetime import datetime, timezone, timedelta
from typing import Optional

from services import llm
from services import tasks_file

logger = logging.getLogger("atlas.dismisser")

IST = timezone(timedelta(hours=5, minutes=30))


async def _list_open_items(ui_items: list[dict] | None = None) -> list[dict]:
    """Merge everything the user might refer to when they say 'mark X done'.

    If *ui_items* is provided (from the frontend's visible card list), use those
    directly — they are what the user actually sees on screen, so matching against
    them is strictly more accurate than re-fetching.
    """
    items: list[dict] = []

    # Tasks — always from the authoritative file
    for t in tasks_file.read_tasks():
        items.append({
            "kind": "task",
            "id": t["id"],
            "title": t["title"],
            "detail": t.get("description", ""),
        })

    # If the frontend sent its visible items, prefer those for emails/events
    if ui_items:
        for ui in ui_items:
            kind = ui.get("kind")
            if kind in ("email", "event"):
                items.append({
                    "kind": kind,
                    "id": ui.get("id", "").replace(f"{kind}-", "", 1),
                    "title": ui.get("title", ""),
                    "detail": ui.get("meta", ""),
                })
        return items

    # Fallback: fetch from APIs (wider window than before)
    try:
        from services import gmail_client
        emails = await gmail_client.list_unread(max_results=20)
        for m in emails:
            from_clean = re.sub(r"\s*<[^>]+>$", "", m.get("from", "")).strip()
            items.append({
                "kind": "email",
                "id": m["id"],
                "title": m.get("subject", "(no subject)"),
                "detail": f"from {from_clean}" if from_clean else "",
            })
    except Exception as e:
        logger.debug("email listing skipped: %s", e)

    # All of today's events (including past — user may want to dismiss them)
    try:
        from services.calendar_client import get_today_events
        events = await get_today_events()
        for e in events:
            try:
                start = datetime.fromisoformat(e["start"].replace("Z", "+00:00"))
            except (KeyError, ValueError, TypeError):
                continue
            items.append({
                "kind": "event",
                "id": e["id"],
                "title": e.get("summary", "(untitled event)"),
                "detail": start.astimezone(IST).strftime("%H:%M"),
            })
    except Exception as e:
        logger.debug("event listing skipped: %s", e)

    return items


async def match(phrase: str, ui_items: list[dict] | None = None) -> dict:
    """Pick the single dismissible item the user means. Returns:
      {"item": {kind, id, title, detail}, "confidence": 0..1, "all": [...]}
      {"item": None, "candidates": [...], "confidence": 0..1}
    """
    items = await _list_open_items(ui_items)
    if not items:
        return {"item": None, "candidates": [], "confidence": 0.0,
                "reason": "no open items"}

    numbered = "\n".join(
        f"{i + 1}. [{it['kind']}] {it['title']} — {it['detail']}"[:200]
        for i, it in enumerate(items)
    )
    system = (
        "You are ATLAS's mark-done matcher. Given a user phrase and a numbered "
        "list of OPEN ITEMS (tasks, emails, events), pick which SINGLE item they "
        'mean. Respond with ONLY a JSON object: {"n": <item number>, '
        '"confidence": <0.0-1.0>}. Return n=0 if the phrase clearly refers to '
        "none of the items. Match by intent, not just keywords — e.g. 'the "
        "Twitter one' → Secure X/Twitter handle."
    )
    prompt = f"## Open items\n{numbered}\n\n## User phrase\n{phrase!r}"

    try:
        result = await llm.complete(
            messages=[{"role": "user", "content": prompt}],
            system=system,
            route="intent_classifier",   # Haiku
            max_tokens=64,
            temperature=0.0,
        )
        text = result["text"].strip()
        fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if fence:
            text = fence.group(1)
        parsed = json.loads(text)
        n = int(parsed.get("n", 0))
        conf = float(parsed.get("confidence", 0.0))
        if 1 <= n <= len(items):
            return {"item": items[n - 1], "confidence": conf, "all": items}
        return {"item": None, "candidates": items, "confidence": conf}
    except Exception as e:
        logger.warning("dismisser match failed: %s", e)
        return {"item": None, "candidates": items, "confidence": 0.0}


async def dismiss(item: dict) -> dict:
    """Execute the mark-done action for a specific item.
    Returns {"kind", "id", "title", "action"} on success or {"error": "..."}.
    """
    kind = item["kind"]
    if kind == "task":
        removed = tasks_file.complete_task(item["id"])
        if removed:
            return {"kind": "task", "id": item["id"], "title": item["title"],
                    "action": "deleted from tasks.md"}
        return {"error": "task not found — already completed?"}

    if kind == "email":
        try:
            from services import gmail_client
            await gmail_client.mark_read(item["id"])
            return {"kind": "email", "id": item["id"], "title": item["title"],
                    "action": "marked read in Gmail"}
        except Exception as e:
            return {"error": f"Gmail mark-read failed: {e}"}

    if kind == "event":
        # No calendar mutation — this is a UI-only dismissal
        return {"kind": "event", "id": item["id"], "title": item["title"],
                "action": "dismissed from ATLAS view (calendar unchanged)"}

    return {"error": f"unknown kind: {kind}"}
