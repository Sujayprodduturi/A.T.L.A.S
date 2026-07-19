"""ATLAS v4 — Chat route with SSE streaming.

POST /chat — accepts user message, classifies intent, streams response.
Injects vault context into system prompt for grounded replies.
"""

import json
import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from services import llm
from services import vault as vault_service
from services import tasks_file
from services import article_fetcher
from services.budget import tracker as budget_tracker
from routes.events import ws_manager
import config

logger = logging.getLogger("atlas.chat")

router = APIRouter(tags=["chat"])

# Load system prompt template
_prompt_dir = Path(__file__).resolve().parent.parent / "prompts"
_system_template = (_prompt_dir / "system_freeform.md").read_text(encoding="utf-8")


class ChatRequest(BaseModel):
    message: str
    conversation: list[dict] = []       # Prior messages for context
    route: Optional[str] = None         # Override auto-routing
    article_url: Optional[str] = None   # Fetch + inject an article for grounded summary


def _build_vault_context() -> str:
    """Gather key vault files into a context block."""
    sections = []

    # Shared task tracker (source of truth across all Cowork sessions)
    tasks = tasks_file.read_tasks()
    if tasks:
        by_section: dict[str, list[str]] = {"HIGH": [], "MEDIUM": [], "LOW": []}
        for t in tasks:
            by_section.setdefault(t["section"], []).append(f"- {t['title']} — {t['description']}")
        rendered = "\n".join(
            f"### {sec}\n" + "\n".join(by_section[sec] or ["_(none)_"])
            for sec in ("HIGH", "MEDIUM", "LOW")
        )
        sections.append(f"## tasks.md (open, shared with Cowork)\n{rendered}")

    # Core ATLAS brain files (always loaded)
    priorities = vault_service.read_priorities()
    if priorities:
        sections.append(f"## Priorities.md\n{priorities}")

    context = vault_service.read_context()
    if context:
        sections.append(f"## Context.md\n{context}")

    prefs = vault_service.read_personal_preferences()
    if prefs:
        sections.append(f"## Personal Preferences.md\n{prefs}")

    email_rules = vault_service.read_email_rules()
    if email_rules:
        sections.append(f"## Email Rules.md\n{email_rules}")

    # Extended context — founder profile, plans, intel
    founder = vault_service.read_founder_context()
    if founder:
        sections.append(f"## Founder Context\n{founder}")

    weekly = vault_service.read_weekly_plan()
    if weekly:
        sections.append(f"## Current Weekly Plan\n{weekly}")

    sprint = vault_service.read_discovery_sprint()
    if sprint:
        sections.append(f"## 30-Day Discovery Sprint\n{sprint}")

    competitors = vault_service.read_competitive_landscape()
    if competitors:
        sections.append(f"## Competitive Landscape\n{competitors}")

    events = vault_service.read_latest_event_scan()
    if events:
        sections.append(f"## Latest Event Scan\n{events}")

    if not sections:
        return "(Vault files not available — answer from general knowledge)"

    return "\n\n---\n\n".join(sections)


def _build_connector_status() -> str:
    """Check which connectors are available and return a status summary."""
    statuses = []

    statuses.append("Vault: CONNECTED (files loaded into your context)")

    try:
        from services.google_auth import is_authenticated
        google_ok = is_authenticated()
    except Exception:
        google_ok = False

    if google_ok:
        statuses.append("Gmail: CONNECTED")
        statuses.append("Calendar: CONNECTED")
    else:
        statuses.append("Gmail: UNAVAILABLE (OAuth credentials not configured)")
        statuses.append("Calendar: UNAVAILABLE (OAuth credentials not configured)")

    statuses.append("Voice/TTS: CONNECTED")

    return "\n".join(statuses)


@router.post("/chat")
async def chat(req: ChatRequest):
    """Stream a chat response via SSE."""

    # Step 1: Classify intent (unless route is overridden)
    route = req.route
    intent_info = None
    if not route:
        try:
            intent_info = await llm.classify_intent(req.message)
            intent = intent_info["intent"]

            # Map intents to LLM routes
            if intent in ("chat", "brief", "news", "status"):
                route = "freeform"
            elif intent in ("email_check", "email_send", "calendar", "vault_read"):
                route = "freeform"
            elif intent == "task_add":
                route = "quick_ack"
            elif intent in ("mute", "sync", "mode_switch"):
                route = "quick_ack"
            else:
                route = "freeform"
        except Exception as e:
            logger.error("Intent classification failed: %s", e)
            # Fall back to freeform on classification failure
            route = "freeform"
            intent_info = None

    # Step 1b: If intent is task_done, resolve the task inline and pin the result
    # into the system prompt so Sonnet reports the outcome accurately.
    task_done_result: Optional[dict] = None
    if intent_info and intent_info.get("intent") == "task_done":
        try:
            match = await tasks_file.match_task(req.message)
            if match.get("task") and match.get("confidence", 0) >= 0.6:
                removed = tasks_file.complete_task(match["task"]["id"])
                if removed:
                    task_done_result = {"status": "completed", "task": removed}
                    await ws_manager.broadcast({
                        "event": "task_completed",
                        "data": {"id": removed["id"], "title": removed["title"]},
                    })
            elif match.get("task"):
                task_done_result = {
                    "status": "low_confidence",
                    "task": match["task"],
                    "confidence": match.get("confidence", 0),
                }
            else:
                task_done_result = {"status": "no_match", "candidates": match.get("candidates", [])[:5]}
        except Exception as e:
            logger.warning("task_done handling failed: %s", e)
            task_done_result = {"status": "error"}

    # Step 2: Build system prompt with vault context, connector status, and temporal context
    vault_context = _build_vault_context()
    connector_status = _build_connector_status()
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    temporal = (
        f"Date: {now.strftime('%A, %d %B %Y')}\n"
        f"Time: {now.strftime('%I:%M %p IST')}\n"
        f"Day {(now.date() - datetime(2026, 7, 9).date()).days} of 90-day MVP mission"
    )
    system_prompt = (
        _system_template
        .replace("{vault_context}", vault_context)
        .replace("{connector_status}", connector_status)
        .replace("{temporal_context}", temporal)
    )

    if task_done_result:
        if task_done_result["status"] == "completed":
            t = task_done_result["task"]
            system_prompt += (
                f"\n\n---\n## JUST-COMPLETED TASK\nYou just marked this task as done "
                f"in tasks.md and removed its line:\n"
                f"- [{t['priority']}] {t['title']} — {t['description']}\n"
                f"Confirm briefly and warmly. Don't restate the task's full description."
            )
        elif task_done_result["status"] == "low_confidence":
            t = task_done_result["task"]
            system_prompt += (
                f"\n\n---\n## TASK MATCH NEEDS CONFIRMATION\nThe user's phrase could "
                f"refer to this open task, but confidence is low ({task_done_result['confidence']:.0%}):\n"
                f"- [{t['priority']}] {t['title']}\n"
                f"Ask the user briefly if this is the one to mark done."
            )
        elif task_done_result["status"] == "no_match":
            cands = task_done_result.get("candidates", [])
            titles = "\n".join(f"- {c['title']}" for c in cands)
            system_prompt += (
                f"\n\n---\n## NO TASK MATCH\nYou couldn't confidently match the user's "
                f"phrase to any open task in tasks.md. Current open tasks:\n{titles}\n"
                f"Say so and ask which one they mean."
            )
        elif task_done_result["status"] == "error":
            system_prompt += (
                "\n\n---\n## TASK COMPLETION ERROR\nSomething went wrong while trying to "
                "update tasks.md. Tell the user and suggest they mark it manually or retry."
            )

    # Step 2b: Fetch the article if the client passed a URL (used by news SUMMARY)
    article_block = None
    if req.article_url:
        try:
            article = await article_fetcher.fetch(req.article_url)
        except Exception as e:
            logger.warning("article_fetcher errored: %s", e)
            article = {"ok": False, "reason": "internal fetch error"}
        if article["ok"]:
            article_block = article
            system_prompt += (
                f"\n\n---\n## SOURCE ARTICLE (extracted for you)\n"
                f"URL: {article['url']}\n"
                f"Title: {article['title']}\n\n"
                f"{article['text']}\n\n"
                f"Base your summary on THIS text. Cite specifics from it. "
                f"Do not invent details not present."
            )
        else:
            system_prompt += (
                f"\n\n---\n## ARTICLE FETCH FAILED\n"
                f"URL: {req.article_url}\n"
                f"Reason: {article.get('reason', 'unknown')}\n"
                f"Tell the user you couldn't reach the article body (likely paywall or "
                f"bot-blocked). Don't invent content. Offer to summarize from the "
                f"headline alone if that's useful."
            )

    # Step 3: Build message list
    messages = list(req.conversation)
    messages.append({"role": "user", "content": req.message})

    # Step 4: Stream response
    from services.agent_registry import registry

    async def generate():
        registry.update(
            "core", state="thinking", progress=20,
            detail="REASONING",
            line=f"Thread · {req.message[:70]}",
        )
        try:
            # Send intent classification first (if we did one)
            if intent_info:
                yield f"data: {json.dumps({'type': 'intent', **intent_info})}\n\n"
            if article_block:
                yield f"data: {json.dumps({'type': 'article_fetched', 'title': article_block['title'], 'chars': article_block['chars']})}\n\n"
            elif req.article_url and not article_block:
                yield f"data: {json.dumps({'type': 'article_failed', 'url': req.article_url})}\n\n"

            # Stream LLM response
            async for chunk in llm.stream(
                messages=messages,
                system=system_prompt,
                route=route,
            ):
                yield f"data: {json.dumps(chunk)}\n\n"

            registry.update(
                "core", state="online", detail="STANDBY",
                stats=[["MODEL", "Sonnet 5 + Haiku 4.5"],
                       ["LAST INTENT", (intent_info or {}).get("intent", route or "freeform")],
                       ["PLAN", "API"]],
            )

        except Exception as e:
            registry.update("core", state="online", detail="STANDBY")
            error_msg = str(e)
            logger.error("Chat stream failed: %s", error_msg)

            # Surface useful error to frontend
            if "authentication" in error_msg.lower() or "401" in error_msg:
                error_msg = "Invalid API key. Check ANTHROPIC_API_KEY in .env"
            elif "rate" in error_msg.lower() or "429" in error_msg:
                error_msg = "Rate limited. Please wait a moment."
            elif "overloaded" in error_msg.lower() or "529" in error_msg:
                error_msg = "API overloaded. Retrying shortly."

            yield f"data: {json.dumps({'type': 'error', 'message': error_msg})}\n\n"

        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/budget")
async def get_budget():
    """Return current month spend summary."""
    return budget_tracker.get_summary()
