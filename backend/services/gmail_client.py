"""ATLAS v4 — Gmail client service.

Uses Google API Python client to read, draft, and send emails.
All operations use Sujay's authenticated Google account.
"""

import asyncio
import base64
import html
import logging
from email.mime.text import MIMEText
from typing import Optional

from googleapiclient.discovery import build

from services.google_auth import get_credentials, is_authenticated


def _clean_snippet(snippet: str) -> str:
    """Gmail snippets come with HTML entities (`&#39;`, `&amp;`, …) — decode
    them and collapse whitespace so the UI shows real punctuation."""
    if not snippet:
        return ""
    return " ".join(html.unescape(snippet).split()).strip()

logger = logging.getLogger("atlas.gmail")

_service = None


def _get_service():
    global _service
    if not is_authenticated():
        _service = None
        raise RuntimeError("Google OAuth token expired or missing — re-auth required")
    if _service is None:
        creds = get_credentials()
        _service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    return _service


def _list_unread_sync(max_results: int = 20) -> list[dict]:
    service = _get_service()
    results = service.users().messages().list(
        userId="me",
        q="is:unread newer_than:3d (category:primary OR (category:social from:linkedin.com))",
        maxResults=max_results,
    ).execute()

    messages = results.get("messages", [])
    threads = []
    for msg in messages:
        detail = service.users().messages().get(
            userId="me",
            id=msg["id"],
            format="metadata",
            metadataHeaders=["From", "Subject", "Date"],
        ).execute()

        headers = {h["name"]: h["value"] for h in detail.get("payload", {}).get("headers", [])}
        threads.append({
            "id": msg["id"],
            "threadId": msg.get("threadId"),
            "from": headers.get("From", ""),
            "subject": html.unescape(headers.get("Subject", "")),
            "date": headers.get("Date", ""),
            "snippet": _clean_snippet(detail.get("snippet", "")),
        })

    return threads


async def list_unread(max_results: int = 20) -> list[dict]:
    """Fetch unread messages from Primary inbox + LinkedIn Social, last 3 days (non-blocking)."""
    return await asyncio.wait_for(asyncio.to_thread(_list_unread_sync, max_results), timeout=20.0)


def _get_thread_sync(thread_id: str) -> dict:
    service = _get_service()
    thread = service.users().threads().get(
        userId="me",
        id=thread_id,
        format="full",
    ).execute()

    messages = []
    for msg in thread.get("messages", []):
        headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        body = _extract_body(msg.get("payload", {}))
        snippet = msg.get("snippet", "")
        messages.append({
            "id": msg["id"],
            "from": headers.get("From", ""),
            "to": headers.get("To", ""),
            "subject": html.unescape(headers.get("Subject", "")),
            "date": headers.get("Date", ""),
            "snippet": _clean_snippet(snippet),
            "body": html.unescape(body) if body else "",
        })

    return {"threadId": thread_id, "messages": messages}


async def get_thread(thread_id: str) -> dict:
    """Fetch full thread content (non-blocking)."""
    return await asyncio.wait_for(asyncio.to_thread(_get_thread_sync, thread_id), timeout=20.0)


def _create_draft_sync(to: str, subject: str, body: str) -> dict:
    service = _get_service()
    message = MIMEText(body)
    message["to"] = to
    message["subject"] = subject

    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8")
    draft = service.users().drafts().create(
        userId="me",
        body={"message": {"raw": raw}},
    ).execute()

    logger.info("Draft created: to=%s subject=%s", to, subject)
    return {"draftId": draft["id"], "to": to, "subject": subject}


async def create_draft(to: str, subject: str, body: str) -> dict:
    """Create a draft email (non-blocking)."""
    return await asyncio.wait_for(asyncio.to_thread(_create_draft_sync, to, subject, body), timeout=20.0)


def _send_email_sync(to: str, subject: str, body: str) -> dict:
    service = _get_service()
    message = MIMEText(body)
    message["to"] = to
    message["subject"] = subject

    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8")
    sent = service.users().messages().send(
        userId="me",
        body={"raw": raw},
    ).execute()

    logger.info("Email sent: to=%s subject=%s id=%s", to, subject, sent["id"])
    return {"messageId": sent["id"], "to": to, "subject": subject}


async def send_email(to: str, subject: str, body: str) -> dict:
    """Send an email directly (non-blocking)."""
    return await asyncio.wait_for(asyncio.to_thread(_send_email_sync, to, subject, body), timeout=20.0)


def _mark_read_sync(message_id: str) -> bool:
    service = _get_service()
    service.users().messages().modify(
        userId="me",
        id=message_id,
        body={"removeLabelIds": ["UNREAD"]},
    ).execute()
    logger.info("Marked read: %s", message_id)
    return True


async def mark_read(message_id: str) -> bool:
    """Mark a message as read (non-blocking)."""
    return await asyncio.wait_for(asyncio.to_thread(_mark_read_sync, message_id), timeout=20.0)


def _extract_body(payload: dict) -> str:
    """Extract plain text body from message payload."""
    if payload.get("mimeType") == "text/plain":
        data = payload.get("body", {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")

    # Check parts recursively
    for part in payload.get("parts", []):
        result = _extract_body(part)
        if result:
            return result

    return ""
