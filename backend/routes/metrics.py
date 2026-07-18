"""ATLAS v5 — Dashboard metrics routes.

GET /topology/live   — live agent-registry snapshot (topology, briefs, drill-downs)
GET /metrics/cost    — month total + per-model split + 7-day daily series
GET /metrics/mission — MVP day clock, validation ring, open decisions
GET /timeline/today  — today's calendar classified for the 06-24 strip
GET /news/latest     — latest intel scan results
POST /intel/scan     — trigger an intel scan now
"""

import logging
import re
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter

from services.agent_registry import registry
from services.budget import tracker as budget_tracker
from services import mission as mission_service
from services import intel_scanner

logger = logging.getLogger("atlas.metrics")

router = APIRouter(tags=["metrics"])

IST = timezone(timedelta(hours=5, minutes=30))

# Timeline classification — title keyword → kind
_FOCUS_RE = re.compile(r"\bfocus|deep work|writing block\b", re.IGNORECASE)
_MEAL_RE = re.compile(r"\bdinner|lunch|breakfast|meal\b", re.IGNORECASE)
_DEADLINE_RE = re.compile(r"\bdeadline|due|expires?|cancels?\b", re.IGNORECASE)


@router.get("/topology/live")
async def topology_live():
    return registry.get_all()


@router.get("/metrics/cost")
async def metrics_cost():
    summary = budget_tracker.get_summary()
    daily = budget_tracker.get_daily_series(7)

    # Per-model month split with short display names
    def short_name(model: str) -> str:
        if "haiku" in model:
            return "HAIKU"
        if "sonnet" in model:
            return "SONNET"
        if "opus" in model:
            return "OPUS"
        return model.upper()[:8]

    split = [
        {"model": short_name(m), "cost": s["cost_usd"]}
        for m, s in summary.get("models", {}).items()
    ]
    split.sort(key=lambda x: -x["cost"])

    return {
        "month_total": summary.get("total_cost_usd", 0.0),
        "month": summary.get("month"),
        "split": split,
        "daily": daily["series"],
        "window_total": daily["window_total"],
        "trend_pct": daily["trend_pct"],
    }


@router.get("/metrics/mission")
async def metrics_mission():
    return mission_service.get_mission()


@router.get("/news/latest")
async def news_latest():
    return intel_scanner.get_latest()


@router.post("/intel/scan")
async def intel_scan_now():
    return await intel_scanner.run_scan()


@router.get("/timeline/today")
async def timeline_today():
    """Today's events positioned on the 06:00–24:00 strip (percentages)."""
    from services.calendar_client import get_today_events

    try:
        events = await get_today_events()
    except Exception as e:
        logger.warning("Timeline calendar fetch failed: %s", e)
        events = []

    blocks = []
    counts = {"events": 0, "focus": 0, "deadlines": 0}

    for evt in events:
        if evt.get("all_day"):
            continue
        try:
            start = datetime.fromisoformat(evt["start"].replace("Z", "+00:00")).astimezone(IST)
            end = datetime.fromisoformat(evt["end"].replace("Z", "+00:00")).astimezone(IST)
        except (ValueError, TypeError, KeyError):
            continue

        title = evt.get("summary", "")
        if _FOCUS_RE.search(title):
            kind = "focus"
            counts["focus"] += 1
        elif _DEADLINE_RE.search(title):
            kind = "deadline"
            counts["deadlines"] += 1
        elif _MEAL_RE.search(title):
            kind = "meal"
            counts["events"] += 1
        else:
            kind = "event"
            counts["events"] += 1

        start_h = start.hour + start.minute / 60
        end_h = end.hour + end.minute / 60
        left = max(0.0, (start_h - 6) / 18 * 100)
        width = max(1.0, (end_h - start_h) / 18 * 100)
        if left >= 100:
            continue

        blocks.append({
            "label": title,
            "kind": kind,
            "left_pct": round(left, 2),
            "width_pct": round(min(width, 100 - left), 2),
            "time": start.strftime("%H:%M"),
        })

    return {"blocks": blocks, "counts": counts}
