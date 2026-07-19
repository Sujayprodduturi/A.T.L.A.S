"""ATLAS v5 — tasks.md HTTP routes.

GET  /tasks/list      — structured tasks from 00 - Context/tasks.md
POST /tasks/complete  — delete a task line by id (used by UI checkbox)
POST /tasks/match     — fuzzy match a phrase to an open task (Haiku)
POST /tasks/add       — append a new task under HIGH/MEDIUM/LOW
"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import tasks_file
from services.agent_registry import registry

logger = logging.getLogger("atlas.routes.tasks_file")

router = APIRouter(prefix="/tasks", tags=["tasks"])


class CompleteRequest(BaseModel):
    id: str


class MatchRequest(BaseModel):
    phrase: str


class AddRequest(BaseModel):
    title: str
    description: str = ""
    priority: str = "MEDIUM"


@router.get("/list")
async def list_tasks():
    tasks = tasks_file.read_tasks()
    counts = {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for t in tasks:
        counts[t["section"]] = counts.get(t["section"], 0) + 1
    return {"tasks": tasks, "counts": counts, "total": len(tasks)}


@router.post("/complete")
async def complete_task(req: CompleteRequest):
    removed = tasks_file.complete_task(req.id)
    if not removed:
        raise HTTPException(404, "Task not found (already completed?)")
    registry.update("library", line=f"tasks.md — completed: {removed['title']}")
    return {"ok": True, "task": removed}


@router.post("/match")
async def match_task(req: MatchRequest):
    return await tasks_file.match_task(req.phrase)


@router.post("/add")
async def add_task(req: AddRequest):
    if not req.title.strip():
        raise HTTPException(400, "Title is required")
    added = tasks_file.add_task(req.title.strip(), req.description, req.priority)
    registry.update("library", line=f"tasks.md — added: {added['title']}")
    return {"ok": True, "task": added}
