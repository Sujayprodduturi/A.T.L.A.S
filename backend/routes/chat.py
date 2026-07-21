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
from services import dismisser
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

            # Map intents to LLM routes. Lookups + summaries → Haiku (66% cheaper).
            # Reasoning-heavy work + tone-matched drafts → Sonnet.
            if intent in ("brief", "status", "chat"):
                route = "freeform"
            elif intent == "email_send":
                route = "draft_reply"        # tone-matched drafting → Sonnet
            elif intent == "email_check":
                route = "email_lookup"       # inbox listing → Haiku
            elif intent == "calendar":
                route = "calendar_lookup"    # schedule listing → Haiku
            elif intent == "news":
                route = "news_summary"       # news questions → Haiku
            elif intent == "vault_read":
                route = "email_lookup"       # simple file lookup → Haiku
            elif intent in ("task_add", "task_done", "mark_done", "task_list"):
                route = "quick_ack"
            elif intent in ("mute", "sync", "mode_switch"):
                route = "quick_ack"
            else:
                route = "freeform"

            # News-summary via URL always uses Haiku regardless of intent —
            # we're just summarizing extracted text
            if req.article_url:
                route = "news_summary"
        except Exception as e:
            logger.error("Intent classification failed: %s", e)
            route = "freeform"
            intent_info = None
    elif req.article_url and req.route == "freeform":
        # Legacy callers with explicit route + article — override to Haiku
        route = "news_summary"

    # Step 1b: Handle mark-done inline (was task_done). Unified across tasks,
    # emails, and events — the dismisser fuzzy-matches to any open item, then
    # runs the right action (delete line / mark read / dismiss). Result is
    # pinned into the system prompt so the model reports outcomes accurately.
    task_done_result: Optional[dict] = None
    intent_name = (intent_info or {}).get("intent")
    if intent_name in ("mark_done", "task_done"):
        try:
            match_result = await dismisser.match(req.message)
            item = match_result.get("item")
            conf = match_result.get("confidence", 0)
            if item and conf >= 0.6:
                outcome = await dismisser.dismiss(item)
                if "error" not in outcome:
                    task_done_result = {"status": "completed", "outcome": outcome}
                    # Broadcast the right event so the UI updates immediately
                    if outcome["kind"] == "task":
                        await ws_manager.broadcast({
                            "event": "task_completed",
                            "data": {"id": outcome["id"], "title": outcome["title"]},
                        })
                    else:
                        # Frontend card ids: `email-<gmailId>` and `event-<calId>`
                        card_id = f"{outcome['kind']}-{outcome['id']}"
                        await ws_manager.broadcast({
                            "event": "item_dismissed",
                            "data": {
                                "id": card_id,
                                "kind": outcome["kind"],
                                "title": outcome["title"],
                            },
                        })
                else:
                    task_done_result = {"status": "error", "reason": outcome["error"]}
            elif item:
                task_done_result = {
                    "status": "low_confidence",
                    "item": item,
                    "confidence": conf,
                }
            else:
                task_done_result = {
                    "status": "no_match",
                    "candidates": match_result.get("candidates", [])[:6],
                }
        except Exception as e:
            logger.warning("mark_done handling failed: %s", e)
            task_done_result = {"status": "error", "reason": str(e)}

    # Step 2: Build the STATIC block (identity, capabilities, rules) with the
    # placeholder still in place — we split at it below so the vault block can
    # get its own cache checkpoint.
    static_intro, _, tail = _system_template.partition("{vault_context}")
    # tail is empty in the current template; keep the split for future-proofing.
    static_intro = static_intro.rstrip()

    vault_context = _build_vault_context()

    # SESSION STATE — always changing, never cached.
    connector_status = _build_connector_status()
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    day_n = (now.date() - datetime(2026, 7, 9).date()).days
    session_state = [
        "## SESSION STATE (live, not cached)",
        "",
        f"Date: {now.strftime('%A, %d %B %Y')}",
        f"Time: {now.strftime('%I:%M %p IST')}",
        f"Day {day_n} of 90-day MVP mission",
        "",
        "Connector status:",
        connector_status,
    ]

    if task_done_result:
        session_state.append("")
        status = task_done_result["status"]
        if status == "completed":
            out = task_done_result["outcome"]
            session_state.append(
                f"### JUST-COMPLETED · {out['kind'].upper()}\n"
                f"You just handled this item and the UI card was dismissed:\n"
                f"- {out['title']}\n"
                f"Action taken: {out['action']}.\n"
                f"Confirm briefly and warmly. One short sentence, no restating the title in full."
            )
        elif status == "low_confidence":
            it = task_done_result["item"]
            session_state.append(
                f"### MATCH NEEDS CONFIRMATION\n"
                f"The user's phrase could refer to this open {it['kind']}, but confidence "
                f"is low ({task_done_result['confidence']:.0%}):\n"
                f"- {it['title']}\n"
                f"Ask the user briefly if this is the one to mark done."
            )
        elif status == "no_match":
            cands = task_done_result.get("candidates", [])
            titles = "\n".join(f"- [{c['kind']}] {c['title']}" for c in cands)
            session_state.append(
                f"### NO MATCH FOR MARK-DONE\n"
                f"You couldn't confidently match the user's phrase to any open item. "
                f"Current open items:\n{titles}\n"
                f"Say so and ask which one they mean."
            )
        elif status == "error":
            session_state.append(
                f"### MARK-DONE ERROR\n"
                f"Something went wrong: {task_done_result.get('reason', 'unknown error')}. "
                f"Tell the user and suggest they mark it manually or retry."
            )

    # Step 2b: Fetch the article if the client passed a URL (used by news SUMMARY)
    article_block = None
    if req.article_url:
        try:
            article = await article_fetcher.fetch(req.article_url)
        except Exception as e:
            logger.warning("article_fetcher errored: %s", e)
            article = {"ok": False, "reason": "internal fetch error"}
        session_state.append("")
        if article["ok"]:
            article_block = article
            session_state.append(
                f"### SOURCE ARTICLE (extracted for you)\n"
                f"URL: {article['url']}\n"
                f"Title: {article['title']}\n\n"
                f"{article['text']}\n\n"
                f"Base your summary on THIS text. Cite specifics from it. "
                f"Do not invent details not present."
            )
        else:
            session_state.append(
                f"### ARTICLE FETCH FAILED\n"
                f"URL: {req.article_url}\n"
                f"Reason: {article.get('reason', 'unknown')}\n"
                f"Tell the user you couldn't reach the article body (likely paywall or "
                f"bot-blocked). Don't invent content. Offer to summarize from the "
                f"headline alone if that's useful."
            )

    # Compose the structured system prompt.
    # Block 1: static intro + rules (rarely changes — part of cache prefix)
    # Block 2: vault context (STABLE within a session — cache checkpoint here)
    # Block 3: session state (temporal, connector, task_done, article — no cache)
    system_prompt = [
        {"type": "text", "text": static_intro},
        {
            "type": "text",
            "text": f"## Current vault context\n{vault_context}",
            "cache_control": {"type": "ephemeral"},
        },
        {"type": "text", "text": "\n".join(session_state)},
    ]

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
