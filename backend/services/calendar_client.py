"""ATLAS v4 — Google Calendar client service.

Reads events from Sujay's calendar — today's events and next 7 days.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from googleapiclient.discovery import build

from services.google_auth import get_credentials, is_authenticated

logger = logging.getLogger("atlas.calendar")

_service = None


def _get_service():
    global _service
    if not is_authenticated():
        _service = None
        raise RuntimeError("Google OAuth token expired or missing — re-auth required")
    if _service is None:
        creds = get_credentials()
        _service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    return _service


async def get_today_events() -> list[dict]:
    """Fetch today's calendar events."""
    now = datetime.now(timezone.utc)
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_of_day = start_of_day + timedelta(days=1)

    return await _fetch_events(start_of_day, end_of_day)


async def get_upcoming_events(days: int = 7) -> list[dict]:
    """Fetch events for the next N days."""
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=days)

    return await _fetch_events(now, end)


def _fetch_events_sync(
    time_min: datetime,
    time_max: datetime,
    max_results: int = 50,
) -> list[dict]:
    """Fetch events between two timestamps (sync helper)."""
    service = _get_service()

    events_result = service.events().list(
        calendarId="primary",
        timeMin=time_min.isoformat(),
        timeMax=time_max.isoformat(),
        maxResults=max_results,
        singleEvents=True,
        orderBy="startTime",
    ).execute()

    events = []
    for event in events_result.get("items", []):
        start = event.get("start", {})
        end = event.get("end", {})

        events.append({
            "id": event.get("id"),
            "summary": event.get("summary", "(No title)"),
            "description": event.get("description", ""),
            "location": event.get("location", ""),
            "start": start.get("dateTime", start.get("date", "")),
            "end": end.get("dateTime", end.get("date", "")),
            "all_day": "date" in start,
            "status": event.get("status", ""),
            "html_link": event.get("htmlLink", ""),
            "attendees": [
                {
                    "email": a.get("email"),
                    "name": a.get("displayName", ""),
                    "response": a.get("responseStatus", ""),
                }
                for a in event.get("attendees", [])
            ],
        })

    logger.info("Fetched %d events (%s to %s)", len(events), time_min.date(), time_max.date())
    return events


async def _fetch_events(
    time_min: datetime,
    time_max: datetime,
    max_results: int = 50,
) -> list[dict]:
    """Fetch events between two timestamps (non-blocking)."""
    return await asyncio.wait_for(
        asyncio.to_thread(_fetch_events_sync, time_min, time_max, max_results),
        timeout=20.0,
    )
