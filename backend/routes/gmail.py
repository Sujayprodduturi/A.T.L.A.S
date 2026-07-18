"""ATLAS v4 — Gmail API routes."""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from services import gmail_client

logger = logging.getLogger("atlas.routes.gmail")

router = APIRouter(prefix="/gmail", tags=["gmail"])


class SendRequest(BaseModel):
    to: str
    subject: str
    body: str


class DraftRequest(BaseModel):
    to: str
    subject: str
    body: str


@router.get("/unread")
async def get_unread(max_results: int = Query(20, ge=1, le=100)):
    """List unread inbox messages."""
    try:
        messages = await gmail_client.list_unread(max_results)
        return {"count": len(messages), "messages": messages}
    except Exception as e:
        logger.error("Gmail unread failed: %s", e)
        raise HTTPException(500, f"Gmail error: {e}")


@router.get("/thread/{thread_id}")
async def get_thread(thread_id: str):
    """Fetch full thread by ID."""
    try:
        return await gmail_client.get_thread(thread_id)
    except Exception as e:
        logger.error("Gmail thread fetch failed: %s", e)
        raise HTTPException(500, f"Gmail error: {e}")


@router.post("/draft")
async def create_draft(req: DraftRequest):
    """Create a draft email."""
    try:
        return await gmail_client.create_draft(req.to, req.subject, req.body)
    except Exception as e:
        logger.error("Gmail draft failed: %s", e)
        raise HTTPException(500, f"Gmail error: {e}")


@router.post("/send")
async def send_email(req: SendRequest):
    """Send an email. Requires explicit confirmation from frontend."""
    from services.agent_registry import registry
    try:
        result = await gmail_client.send_email(req.to, req.subject, req.body)
        registry.update("dispatch", line=f"Sent mail → {req.to}: {req.subject[:40]}")
        return result
    except Exception as e:
        logger.error("Gmail send failed: %s", e)
        raise HTTPException(500, f"Gmail error: {e}")


@router.post("/mark-read/{message_id}")
async def mark_read(message_id: str):
    """Mark a message as read."""
    from services.agent_registry import registry
    try:
        await gmail_client.mark_read(message_id)
        registry.update("dispatch", line="Marked message read")
        return {"ok": True, "messageId": message_id}
    except Exception as e:
        logger.error("Gmail mark-read failed: %s", e)
        raise HTTPException(500, f"Gmail error: {e}")
