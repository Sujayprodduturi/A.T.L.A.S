"""ATLAS v4 — Chat route with SSE streaming.

POST /chat — accepts user message, classifies intent, streams response.
Injects vault context into system prompt for grounded replies.
"""

import asyncio
import json
import logging
import re
import time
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
from services import scheduled_tasks
from services import article_fetcher
from services import orchestrator
from services.budget import tracker as budget_tracker
from routes.events import ws_manager
import config

logger = logging.getLogger("atlas.chat")

router = APIRouter(tags=["chat"])

# Load system prompt template
_prompt_dir = Path(__file__).resolve().parent.parent / "prompts"
_system_template = (_prompt_dir / "system_freeform.md").read_text(encoding="utf-8")

# Short in-memory cache so chat never stalls 2-6s waiting on Gmail/Calendar HTTP calls
_context_cache: dict = {"emails": [], "emails_ts": 0.0, "events": [], "events_ts": 0.0}
_CONTEXT_TTL = 90.0


async def _get_cached_emails() -> list[dict]:
    now = time.time()
    if now - _context_cache["emails_ts"] < _CONTEXT_TTL:
        return _context_cache["emails"]
    try:
        from services import gmail_client
        items = await asyncio.wait_for(gmail_client.list_unread(max_results=12), timeout=2.0)
        _context_cache["emails"] = items
        _context_cache["emails_ts"] = now
        return items
    except Exception:
        return _context_cache["emails"]


async def _get_cached_events() -> list[dict]:
    now = time.time()
    if now - _context_cache["events_ts"] < _CONTEXT_TTL:
        return _context_cache["events"]
    try:
        from services.calendar_client import get_today_events
        items = await asyncio.wait_for(get_today_events(), timeout=2.0)
        _context_cache["events"] = items
        _context_cache["events_ts"] = now
        return items
    except Exception:
        return _context_cache["events"]


class ChatRequest(BaseModel):
    message: str
    conversation: list[dict] = []       # Prior messages for context
    route: Optional[str] = None         # Override auto-routing
    article_url: Optional[str] = None   # Fetch + inject an article for grounded summary
    visible_items: Optional[list[dict]] = None  # Frontend's visible card list for dismisser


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

    # Step 0: Deterministic keyword overrides — UI commands that must not
    # depend on probabilistic LLM classification.
    _msg_lower = req.message.lower().strip()
    _sleep_patterns = [
        "done for the day", "done for today", "day off", "sleep time",
        "signing off", "sign off", "i'm out", "shutting down",
        "going offline", "call it a day", "good night", "goodnight",
        "logging off", "winding down", "taking a break", "take a break",
        "atlas done", "that's it for today", "clocking out", "clock out",
        "off for the day", "off for today", "end of day", "eod",
    ]
    _forced_intent = None
    for pat in _sleep_patterns:
        if pat in _msg_lower:
            _forced_intent = "sleep_mode"
            break

    # Step 1: Classify intent (unless route is overridden)
    route = req.route
    intent_info = None
    if not route:
        if _forced_intent:
            intent_info = {"intent": _forced_intent, "confidence": 1.0,
                           "model": "keyword", "tokens": 0}
            intent = _forced_intent
        else:
            try:
                intent_info = await llm.classify_intent(req.message)
                intent = intent_info["intent"]
            except Exception as e:
                logger.error("Intent classification failed: %s", e)
                route = "freeform"
                intent_info = None
                intent = "chat"

        # Map intents to LLM routes. Lookups + summaries → Haiku (66% cheaper).
        # Reasoning-heavy work + tone-matched drafts → Sonnet.
        if not route:
            if intent in ("brief", "status", "chat"):
                route = "freeform"
            elif intent == "email_send":
                route = "draft_reply"
            elif intent == "email_check":
                route = "email_lookup"
            elif intent == "calendar":
                route = "calendar_lookup"
            elif intent == "news":
                route = "news_summary"
            elif intent == "vault_read":
                route = "email_lookup"
            elif intent in ("task_add", "task_done", "mark_done", "task_list"):
                route = "quick_ack"
            elif intent in ("orchestrate", "approval_reply"):
                route = "quick_ack"
            elif intent == "scheduled_query":
                route = "freeform"
            elif intent in ("mute", "sync", "mode_switch", "sleep_mode"):
                route = "quick_ack"
            else:
                route = "freeform"

            if req.article_url:
                route = "news_summary"
    elif req.article_url and req.route == "freeform":
        route = "news_summary"

    # Step 1b: Handle mark-done inline (was task_done). Unified across tasks,
    # emails, and events — the dismisser fuzzy-matches to any open item, then
    # runs the right action (delete line / mark read / dismiss). Result is
    # pinned into the system prompt so the model reports outcomes accurately.
    task_done_result: Optional[dict] = None
    intent_name = (intent_info or {}).get("intent")
    if intent_name in ("mark_done", "task_done"):
        try:
            match_result = await dismisser.match(req.message, ui_items=req.visible_items)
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

    # Step 1c: Handle task_add — extract title/desc/priority via Haiku,
    # write to tasks.md, and broadcast so the UI card appears immediately.
    task_add_result: Optional[dict] = None
    if intent_name == "task_add":
        try:
            extract_result = await llm.complete(
                messages=[{"role": "user", "content": req.message}],
                system=(
                    "You are ATLAS's task parser. Extract the task the user wants to add. "
                    "Respond with ONLY a JSON object (no markdown fences): "
                    '{"title": "<short task name, max 60 chars>", '
                    '"description": "<one-line context, max 120 chars, or empty string>", '
                    '"priority": "<HIGH|MEDIUM|LOW>"}\n'
                    "Default to MEDIUM unless the user says urgent/important (HIGH) or "
                    "nice-to-have/someday (LOW)."
                ),
                route="intent_classifier",
                max_tokens=128,
                temperature=0.0,
            )
            text = extract_result["text"].strip()
            fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
            if fence:
                text = fence.group(1)
            parsed = json.loads(text)
            title = parsed.get("title", "").strip()
            if title:
                added = tasks_file.add_task(
                    title,
                    parsed.get("description", "").strip(),
                    parsed.get("priority", "MEDIUM"),
                )
                task_add_result = {"status": "added", "task": added}
                await ws_manager.broadcast({
                    "event": "task_added", "data": added,
                })
            else:
                task_add_result = {"status": "no_title"}
        except Exception as e:
            logger.warning("task_add handling failed: %s", e)
            task_add_result = {"status": "error", "reason": str(e)}

    # Step 1c½: Handle sleep_mode — flag for SSE event after response completes.
    sleep_mode_active = False
    if intent_name == "sleep_mode":
        sleep_mode_active = True

    # Step 1d: Handle scheduled task queries — check today's saved output first,
    # trigger locally if we know how, otherwise say honestly it hasn't run yet.
    scheduled_result: Optional[dict] = None
    if intent_name == "scheduled_query":
        try:
            match = await scheduled_tasks.match_task(req.message)
            task = match.get("task")
            conf = match.get("confidence", 0)
            if task and conf >= 0.55:
                output = scheduled_tasks.get_today(task)
                scheduled_result = {"status": "found_today" if output["exists"] else "not_run_today",
                                    "task": task, "output": output}
            elif task:
                scheduled_result = {"status": "low_confidence", "task": task, "confidence": conf}
            else:
                scheduled_result = {"status": "no_match", "candidates": match.get("candidates", [])[:6]}
        except Exception as e:
            logger.warning("scheduled_query handling failed: %s", e)
            scheduled_result = {"status": "error", "reason": str(e)}

    # Step 1e: Handle orchestrate — dispatch a new T3 session or report queue status
    orchestrate_result: Optional[dict] = None
    if intent_name == "orchestrate":
        try:
            extract = await llm.complete(
                messages=[{"role": "user", "content": req.message}],
                system=(
                    "You are ATLAS's T3 orchestrator parser. Determine whether the user wants to "
                    "dispatch a new T3 worker session or just check the queue status.\n"
                    "Respond with ONLY a JSON object (no markdown):\n"
                    '{"action": "dispatch" | "status", '
                    '"project": "content" | "atlas" | "copilot" | "agent-stack", '
                    '"workflow": "twist-mechanics" | "mic-respawn" | "grain" | "custom", '
                    '"title": "<short title, max 60 chars>", '
                    '"message": "<clear task prompt for the T3 worker>"}'
                ),
                route="intent_classifier",
                max_tokens=200,
                temperature=0.0,
            )
            raw_t = extract["text"].strip()
            fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw_t, re.DOTALL)
            if fence:
                raw_t = fence.group(1)
            parsed = json.loads(raw_t)
            if parsed.get("action") == "dispatch" and parsed.get("message"):
                job = await orchestrator.dispatch_job(
                    project=parsed.get("project") or "content",
                    workflow=parsed.get("workflow") or "custom",
                    title=parsed.get("title") or None,
                    message=parsed["message"],
                )
                orchestrate_result = {"status": "dispatched", "job": job}
            else:
                jobs = orchestrator.list_jobs(limit=10)
                orchestrate_result = {"status": "status", "jobs": jobs}
        except Exception as e:
            logger.warning("orchestrate handling failed: %s", e)
            orchestrate_result = {"status": "error", "reason": str(e)}

    # Step 1f: Handle approval_reply — approve, revise, or cancel an awaiting job
    approval_result: Optional[dict] = None
    if intent_name == "approval_reply":
        try:
            pending_jobs = orchestrator.list_jobs(state=orchestrator.STATE_AWAITING_SUJAY, limit=10)
            all_recent = pending_jobs or orchestrator.list_jobs(limit=10)
            if not all_recent:
                approval_result = {"status": "no_jobs"}
            else:
                candidates_summary = "\n".join(
                    f"- id={j['id']} workflow={j['workflow']} state={j['state']} title={j['title']}"
                    for j in all_recent
                )
                extract = await llm.complete(
                    messages=[{
                        "role": "user",
                        "content": f"User message: {req.message}\n\nCandidate jobs:\n{candidates_summary}",
                    }],
                    system=(
                        "Match the user's approval/revision/cancel reply to one candidate job.\n"
                        "Respond with ONLY a JSON object (no markdown):\n"
                        '{"action": "approve" | "revise" | "cancel", '
                        '"job_id": "<exact id from candidates or empty string>", '
                        '"publish_at_ist": "<requested schedule time if any, else empty string>", '
                        '"feedback": "<revision instructions or approval note>"}'
                    ),
                    route="intent_classifier",
                    max_tokens=200,
                    temperature=0.0,
                )
                raw_t = extract["text"].strip()
                fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw_t, re.DOTALL)
                if fence:
                    raw_t = fence.group(1)
                parsed = json.loads(raw_t)
                target_id = (parsed.get("job_id") or "").strip()
                if not target_id and len(pending_jobs) == 1:
                    target_id = pending_jobs[0]["id"]
                action = (parsed.get("action") or "").lower()
                if not target_id:
                    approval_result = {"status": "ambiguous", "candidates": all_recent[:5]}
                elif action == "approve":
                    job = await orchestrator.approve_job(
                        target_id,
                        note=parsed.get("feedback", ""),
                        publish_at_ist=parsed.get("publish_at_ist", ""),
                    )
                    approval_result = {"status": "approved", "job": job}
                elif action == "revise":
                    fb = (parsed.get("feedback") or req.message).strip()
                    job = await orchestrator.revise_job(target_id, fb, by_supervisor=False)
                    approval_result = {"status": "revised", "job": job}
                elif action == "cancel":
                    job = await orchestrator.cancel_job(target_id, reason=parsed.get("feedback") or "Cancelled via chat")
                    approval_result = {"status": "cancelled", "job": job}
                else:
                    approval_result = {"status": "ambiguous", "candidates": all_recent[:5]}
        except Exception as e:
            logger.warning("approval_reply handling failed: %s", e)
            approval_result = {"status": "error", "reason": str(e)}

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
    session_state = [
        "## SESSION STATE (live, not cached)",
        "",
        f"Date: {now.strftime('%A, %d %B %Y')}",
        f"Time: {now.strftime('%I:%M %p IST')}",
        "",
        "Connector status:",
        connector_status,
    ]

    # Inject compact active T3 orchestrator queue & pending approvals (Block 3 only)
    try:
        recent_jobs = orchestrator.list_jobs(limit=8)
        if recent_jobs:
            job_lines = []
            for j in recent_jobs:
                wo = j.get("worker_output") or {}
                verdict = wo.get("video_reviewer_verdict") or j.get("qa_verdict") or "-"
                job_lines.append(
                    f"- [{j['id']}] {j['workflow']} · {j['state']} · rev {j['revision_count']}/{j['max_revisions']} · QA={verdict} — {j['title'][:60]}"
                )
            session_state.append("")
            session_state.append(
                "### ACTIVE T3 SESSIONS & APPROVALS\n"
                + "\n".join(job_lines)
            )
    except Exception:
        pass

    # Inject cached email + event summaries in parallel (zero latency on cache hit)
    try:
        loaded_emails, loaded_events = await asyncio.gather(
            _get_cached_emails(),
            _get_cached_events(),
        )
        if loaded_emails:
            email_lines = []
            for m in loaded_emails[:10]:
                sender = (m.get("from") or "").replace("<", "(").replace(">", ")")[:60]
                subj = (m.get("subject") or "(no subject)")[:80]
                email_lines.append(f"- {subj} — from {sender}")
            session_state.append("")
            session_state.append(
                "### LOADED EMAILS (Primary + LinkedIn, last 3 days)\n"
                + "\n".join(email_lines)
            )
        if loaded_events:
            event_lines = []
            for ev in loaded_events[:8]:
                summary = (ev.get("summary") or "(no title)")[:60]
                start_str = ev.get("start", "")
                try:
                    st = datetime.fromisoformat(start_str.replace("Z", "+00:00")).astimezone(ist)
                    time_str = st.strftime("%H:%M")
                except (ValueError, TypeError):
                    time_str = "all-day"
                event_lines.append(f"- {time_str} · {summary}")
            session_state.append("")
            session_state.append(
                "### TODAY'S CALENDAR\n"
                + "\n".join(event_lines)
            )
    except Exception:
        pass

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

    if task_add_result:
        session_state.append("")
        if task_add_result["status"] == "added":
            t = task_add_result["task"]
            session_state.append(
                f"### JUST ADDED TASK\n"
                f"Successfully added to tasks.md under {t['priority']}:\n"
                f"- **{t['title']}**"
                + (f" — {t['description']}" if t.get("description") else "")
                + f"\nConfirm briefly — one sentence. Don't repeat the full title back verbatim."
            )
        elif task_add_result["status"] == "no_title":
            session_state.append(
                "### TASK ADD FAILED\n"
                "Could not extract a task title from the message. "
                "Ask the user to clarify what task they want to add."
            )
        elif task_add_result["status"] == "error":
            session_state.append(
                f"### TASK ADD ERROR\n"
                f"Write failed: {task_add_result.get('reason', 'unknown')}. "
                f"Tell the user and suggest the + button as a fallback."
            )

    if sleep_mode_active:
        session_state.append("")
        session_state.append(
            "### SLEEP MODE ACTIVATED\n"
            "Sujay is signing off for the day.\n"
            "Give a warm, brief farewell — one or two sentences max. Be supportive "
            "and genuine. Match the tone to a loyal chief of staff sending his boss off. "
            "Don't mention the screen, the UI, dimming, or anything visual. "
            "Don't list tasks or agenda items — just a clean goodbye."
        )

    if scheduled_result:
        session_state.append("")
        s = scheduled_result["status"]
        if s == "found_today":
            t = scheduled_result["task"]
            o = scheduled_result["output"]
            # Trim overly long content so we don't blow the context window
            content = o["content"]
            if len(content) > 12000:
                content = content[:12000] + "\n\n[...truncated for length]"
            session_state.append(
                f"### SCHEDULED TASK · {t['name'].upper()} · TODAY'S OUTPUT\n"
                f"File: {o['path']}\n"
                f"Date: {o['date']}\n\n"
                f"---\n{content}\n---\n\n"
                f"Read this back to the user in a concise summary. Cite specifics from it. "
                f"Don't invent anything not in the file. If the user asks for more detail, "
                f"quote directly from the content above."
            )
        elif s == "not_run_today":
            t = scheduled_result["task"]
            o = scheduled_result["output"]
            recent = o.get("most_recent")
            session_state.append(
                f"### SCHEDULED TASK · {t['name'].upper()} · NOT RUN TODAY\n"
                f"Task: {t['name']} — {t['description']}\n"
                f"Expected file: {o['expected_path']}\n"
                f"Frequency: {t['frequency']}\n"
                f"Most recent output: {recent or 'none on record'}\n\n"
                f"Tell the user honestly that today's version hasn't been generated yet. "
                f"If a previous run exists, offer to read the most recent one. Do NOT invent "
                f"a fresh brief — you don't have the source data those scheduled tasks pull from."
            )
        elif s == "low_confidence":
            t = scheduled_result["task"]
            session_state.append(
                f"### SCHEDULED TASK MATCH UNSURE\n"
                f"The user might mean: {t['name']}. Confidence "
                f"{scheduled_result['confidence']:.0%}. Ask which one they want to see."
            )
        elif s == "no_match":
            cands = scheduled_result.get("candidates", [])
            names = "\n".join(f"- {c['name']} — {c['description']}" for c in cands)
            session_state.append(
                f"### SCHEDULED TASK MATCH FAILED\n"
                f"No confident match to the user's phrase. Registered scheduled tasks:\n"
                f"{names}\n"
                f"Tell them the list and ask which one they want."
            )
        elif s == "error":
            session_state.append(
                f"### SCHEDULED TASK ERROR\n"
                f"Registry lookup failed: {scheduled_result.get('reason', 'unknown')}."
            )

    if orchestrate_result:
        session_state.append("")
        st = orchestrate_result["status"]
        if st == "dispatched":
            j = orchestrate_result["job"]
            session_state.append(
                f"### T3 SESSION DISPATCHED\n"
                f"Launched `{j['id']}` ({j['workflow']} in {j['project']}): {j['title']}.\n"
                f"Confirm concisely in 1-2 sentences."
            )
        elif st == "status":
            jobs = orchestrate_result.get("jobs", [])
            session_state.append(
                f"### T3 ORCHESTRATOR QUEUE ({len(jobs)} recent jobs)\n"
                "Summarize active sessions and any items awaiting Sujay's approval from ACTIVE T3 SESSIONS & APPROVALS above."
            )
        else:
            session_state.append(
                f"### ORCHESTRATOR ERROR\nFailed: {orchestrate_result.get('reason', 'unknown')}."
            )

    if approval_result:
        session_state.append("")
        st = approval_result["status"]
        if st in ("approved", "revised", "cancelled"):
            j = approval_result["job"]
            session_state.append(
                f"### APPROVAL ACTION COMPLETED ({st.upper()})\n"
                f"Job `{j['id']}` ({j['workflow']} — {j['title']}) is now `{j['state']}`.\n"
                f"Confirm concisely in 1 sentence."
            )
        elif st == "no_jobs":
            session_state.append(
                "### NO PENDING APPROVALS\nThere are no orchestrator jobs awaiting approval right now."
            )
        elif st == "ambiguous":
            cands = approval_result.get("candidates", [])
            lines = "\n".join(f"- {c['id']} ({c['workflow']}): {c['title']}" for c in cands)
            session_state.append(
                f"### APPROVAL TARGET AMBIGUOUS\nAsk Sujay which job he meant:\n{lines}"
            )
        else:
            session_state.append(
                f"### APPROVAL ERROR\nFailed: {approval_result.get('reason', 'unknown')}."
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

    # Step 3½: Enable the web-search server tool on answer-generating routes so
    # ATLAS can pull live, real-world context. The model decides when to search;
    # WEB_SEARCH_MAX_USES caps searches (and cost) per query. Keeping the tool
    # list byte-identical across freeform requests preserves the vault cache.
    web_tools = None
    if config.WEB_SEARCH_ENABLED and route in ("freeform", "news_summary"):
        web_tools = [{
            "type": "web_search_20250305",
            "name": "web_search",
            "max_uses": config.WEB_SEARCH_MAX_USES,
        }]

    # Voice-latency: Sonnet 5 defaults to adaptive thinking ON, which delays the
    # first spoken word by seconds. For the interactive chat route, disable it so
    # ATLAS starts talking immediately. (Web search still grounds the answer.)
    thinking_cfg = {"type": "disabled"} if route == "freeform" else None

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

            # Stream LLM response (crisp max_tokens keeps latency low and replies punchy)
            reply_max_tokens = 320 if route == "quick_ack" else 750
            async for chunk in llm.stream(
                messages=messages,
                system=system_prompt,
                route=route,
                max_tokens=reply_max_tokens,
                tools=web_tools,
                thinking=thinking_cfg,
            ):
                yield f"data: {json.dumps(chunk)}\n\n"

            if sleep_mode_active:
                yield f"data: {json.dumps({'type': 'sleep_mode'})}\n\n"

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
