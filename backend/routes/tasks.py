"""ATLAS v4 — Scheduled tasks routes.

POST /task/run/{name} — Run a named task (morning_brief, evening_digest, etc.)
GET  /task/list        — List available tasks
"""

import logging

from fastapi import APIRouter, HTTPException

from services import tasks_bridge

logger = logging.getLogger("atlas.routes.tasks")

router = APIRouter(prefix="/task", tags=["tasks"])


@router.get("/list")
async def list_tasks():
    """List all available scheduled tasks."""
    return {"tasks": tasks_bridge.list_tasks()}


@router.post("/run/{name}")
async def run_task(name: str):
    """Run a named scheduled task.

    Available tasks: morning_brief, evening_digest, inbox_triage, news_scan
    """
    try:
        result = await tasks_bridge.run_task(name)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error("Task '%s' failed: %s", name, e)
        raise HTTPException(status_code=500, detail=f"Task failed: {e}")
