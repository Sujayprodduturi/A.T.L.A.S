"""ATLAS v4 — Calendar API routes."""

import logging
from fastapi import APIRouter, HTTPException, Query

from services import calendar_client

logger = logging.getLogger("atlas.routes.calendar")

router = APIRouter(prefix="/calendar", tags=["calendar"])


@router.get("/today")
async def get_today():
    """Get today's calendar events."""
    try:
        events = await calendar_client.get_today_events()
        return {"count": len(events), "events": events}
    except Exception as e:
        logger.error("Calendar today failed: %s", e)
        raise HTTPException(500, f"Calendar error: {e}")


@router.get("/upcoming")
async def get_upcoming(days: int = Query(7, ge=1, le=30)):
    """Get events for the next N days."""
    try:
        events = await calendar_client.get_upcoming_events(days)
        return {"count": len(events), "events": events}
    except Exception as e:
        logger.error("Calendar upcoming failed: %s", e)
        raise HTTPException(500, f"Calendar error: {e}")
