"""ATLAS v4 — LLM service with tiered model routing.

Design principle: NO HARDCODED REPLIES.
Every response — including quick acks — routes through a model.
ATLAS is an autonomous agentic system, not a script.

Routing:
  intent_classifier → Haiku 4.5  (fast, cheap)
  quick_ack         → Haiku 4.5  (short, varied, model-generated)
  freeform          → Sonnet 5   (reasoning, summaries, drafts)
  file_summary      → Sonnet 5   (long-context extraction)
  event_brief       → Sonnet 5   (explain "why this matters")
  draft_reply       → Sonnet 5   (tone-matched)
"""

import logging
from typing import AsyncGenerator, Optional

import anthropic

import config
from services.budget import tracker as budget_tracker

logger = logging.getLogger("atlas.llm")

# ─── Route → Model mapping ───
# Sonnet stays for actual reasoning (freeform chat, tone-matched drafts,
# briefs). Haiku handles lookups/summaries of already-structured data —
# cheaper AND fast enough on that shape of task.
_MODEL_MAP: dict[str, str] = {
    "intent_classifier": config.ANTHROPIC_MODEL_FAST,
    "quick_ack": config.ANTHROPIC_MODEL_FAST,
    "email_lookup": config.ANTHROPIC_MODEL_FAST,      # "what's in my inbox"
    "calendar_lookup": config.ANTHROPIC_MODEL_FAST,   # "what's on my calendar"
    "news_summary": config.ANTHROPIC_MODEL_FAST,      # summaries of extracted articles
    "freeform": config.ANTHROPIC_MODEL_REASONING,
    "file_summary": config.ANTHROPIC_MODEL_REASONING,
    "event_brief": config.ANTHROPIC_MODEL_REASONING,
    "draft_reply": config.ANTHROPIC_MODEL_REASONING,
    "qa_supervisor": config.ANTHROPIC_MODEL_REASONING,
}

# ─── Singleton client ───
_client: Optional[anthropic.AsyncAnthropic] = None


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        if not config.ANTHROPIC_API_KEY:
            raise RuntimeError("ANTHROPIC_API_KEY not set in .env")
        _client = anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY)
    return _client


def get_model_for_route(route: str) -> str:
    """Return the model string for a given route."""
    return _MODEL_MAP.get(route, config.ANTHROPIC_MODEL_REASONING)


async def complete(
    messages: list[dict],
    system=None,   # str | list[dict] — list form enables prompt caching
    route: str = "freeform",
    max_tokens: int = 4096,
    temperature: Optional[float] = None,
) -> dict:
    """Non-streaming completion. Returns full response + metadata."""
    client = _get_client()
    model = get_model_for_route(route)

    logger.info("LLM call: route=%s model=%s msgs=%d", route, model, len(messages))

    kwargs = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    if system:
        kwargs["system"] = system

    response = await client.messages.create(**kwargs)

    # Track usage — include cache read/write breakdown for accurate cost
    usage = response.usage
    total_spend = budget_tracker.record_usage(
        model=model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_creation_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
        cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
    )

    result_text = ""
    for block in response.content:
        if block.type == "text":
            result_text += block.text

    logger.info(
        "LLM response: model=%s in=%d out=%d cost_this_month=$%.4f",
        model,
        usage.input_tokens,
        usage.output_tokens,
        total_spend,
    )

    return {
        "text": result_text,
        "model": model,
        "route": route,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "monthly_spend": total_spend,
        "stop_reason": response.stop_reason,
    }


def _extract_sources(content) -> list[dict]:
    """Pull {title, url} entries out of web_search_tool_result blocks."""
    sources: list[dict] = []
    seen: set[str] = set()
    for block in content or []:
        if getattr(block, "type", None) != "web_search_tool_result":
            continue
        results = getattr(block, "content", None) or []
        # An error result is a single object, not a list of pages.
        if isinstance(results, dict) or getattr(results, "type", "") == "web_search_tool_result_error":
            continue
        for r in results:
            url = getattr(r, "url", None)
            if not url or url in seen:
                continue
            seen.add(url)
            sources.append({"title": getattr(r, "title", None) or url, "url": url})
    return sources


async def stream(
    messages: list[dict],
    system=None,   # str | list[dict] — list form enables prompt caching
    route: str = "freeform",
    max_tokens: int = 4096,
    temperature: Optional[float] = None,
    tools: Optional[list[dict]] = None,   # e.g. Anthropic web_search server tool
    thinking: Optional[dict] = None,      # e.g. {"type": "disabled"} for low-latency voice
) -> AsyncGenerator[dict, None]:
    """Streaming completion. Yields chunks with text deltas and final metadata.

    When `tools` includes the web_search server tool, Claude runs searches on
    Anthropic's servers mid-response. We surface a `web_search` chunk when a
    search starts and a `sources` chunk (citations) once the turn completes.
    Server-tool loops can return stop_reason="pause_turn"; we re-invoke to
    continue, up to a small cap.
    """
    client = _get_client()
    model = get_model_for_route(route)

    logger.info("LLM stream: route=%s model=%s msgs=%d tools=%s",
                route, model, len(messages), bool(tools))

    input_tokens = 0
    output_tokens = 0
    cache_creation_tokens = 0
    cache_read_tokens = 0
    web_search_requests = 0
    sources: list[dict] = []

    convo = list(messages)
    max_continuations = 3

    for _attempt in range(max_continuations + 1):
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": convo,
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        if thinking:
            kwargs["thinking"] = thinking

        async with client.messages.stream(**kwargs) as stream_resp:
            async for event in stream_resp:
                if event.type == "content_block_delta":
                    if hasattr(event.delta, "text"):
                        yield {"type": "text_delta", "text": event.delta.text}

                elif event.type == "content_block_start":
                    block = getattr(event, "content_block", None)
                    if getattr(block, "type", None) == "server_tool_use" \
                            and getattr(block, "name", None) == "web_search":
                        query = ""
                        binp = getattr(block, "input", None)
                        if isinstance(binp, dict):
                            query = binp.get("query", "") or ""
                        yield {"type": "web_search", "query": query}

            final = await stream_resp.get_final_message()

        # Accumulate usage across (possibly multiple) billed requests.
        usage = getattr(final, "usage", None)
        if usage:
            input_tokens += getattr(usage, "input_tokens", 0) or 0
            output_tokens += getattr(usage, "output_tokens", 0) or 0
            cache_creation_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
            cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
            stu = getattr(usage, "server_tool_use", None)
            if stu is not None:
                web_search_requests += getattr(stu, "web_search_requests", 0) or 0

        sources.extend(_extract_sources(getattr(final, "content", None)))

        # Server tool paused mid-turn — re-send with the partial assistant turn
        # appended so it resumes. Any other stop reason ends the turn.
        if getattr(final, "stop_reason", None) == "pause_turn":
            convo = convo + [{"role": "assistant", "content": final.content}]
            continue
        break

    total_spend = budget_tracker.record_usage(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_tokens=cache_creation_tokens,
        cache_read_tokens=cache_read_tokens,
    )
    if web_search_requests:
        total_spend = budget_tracker.record_web_search(web_search_requests)

    logger.info(
        "LLM stream done: model=%s in=%d cache_w=%d cache_r=%d out=%d web=%d cost=$%.4f",
        model, input_tokens, cache_creation_tokens, cache_read_tokens,
        output_tokens, web_search_requests, total_spend,
    )

    if sources:
        # De-dup across continuations, preserve order.
        seen, deduped = set(), []
        for s in sources:
            if s["url"] not in seen:
                seen.add(s["url"])
                deduped.append(s)
        yield {"type": "sources", "sources": deduped}

    yield {
        "type": "done",
        "model": model,
        "route": route,
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read_tokens,
        "output_tokens": output_tokens,
        "web_search_requests": web_search_requests,
        "monthly_spend": total_spend,
    }


async def classify_intent(user_message: str) -> dict:
    """Classify user intent using Haiku 4.5. Returns intent + confidence."""
    system_prompt = """You are ATLAS's intent classifier. Given the user's message, classify it into exactly one intent.

Respond with ONLY a JSON object (no markdown, no explanation):
{"intent": "<intent>", "confidence": <0.0-1.0>}

Valid intents:
- "chat" — freeform conversation, questions, reasoning
- "brief" — wants a fresh brief generated by ATLAS from current vault state (not a saved scheduled brief)
- "scheduled_query" — wants a scheduled task report by name: "what's my morning brief today", "read the weekly council review", "what's the event scan", "run daily brief"
- "email_check" — wants to see inbox, unread, specific emails
- "email_send" — wants to send or draft an email
- "calendar" — wants to see schedule, events
- "task_add" — wants to add a task to their list
- "mark_done" — user says something is finished/handled: a task, an unread email, or an event on the dashboard. Phrases like "done with X", "finished the Y", "mark X done", "I've completed Z", "mark that email read", "dismiss the fundraiser event"
- "task_list" — wants to see current tasks/priorities
- "news" — wants news or competitor intel
- "agents_run" — wants to trigger a managed agent
- "orchestrate" — wants to launch, run, or check status of a T3 Code production session or repo job: e.g. "make today's Twist Mechanics Short", "start a Mic Respawn clip", "kick off a GRAIN reel", "what T3 sessions are running", "check orchestrator queue"
- "approval_reply" — wants to approve, schedule, request revisions on, or cancel a pending ATLAS orchestrator job awaiting approval: e.g. "approve the GRAIN reel and schedule at 7 PM IST", "revise the Twist Mechanics short — tighten the hook", "cancel the Mic Respawn job"
- "vault_read" — wants to read a vault file
- "sleep_mode" — user is done for the day, signing off, taking a day off, or winding down. This is NOT mute — it is an end-of-session farewell. Match this for: "done for the day", "done for today", "day off", "sleep time", "signing off", "I'm out", "shutting down", "going offline", "taking a break", "ATLAS done for the day", "call it a day", "good night", "logging off", "winding down". If the message implies the user is LEAVING or STOPPING WORK, use sleep_mode — not mute.
- "mode_switch" — wants to switch mode (ops/focus/evening)
- "mute" — wants to toggle voice on/off. ONLY use this for explicit mute/unmute requests like "mute", "unmute", "go quiet", "turn off voice", "stop talking". Do NOT use this for end-of-day / signing off — that is sleep_mode.
- "sync" — wants to sync vault (no-op but acknowledge)
- "status" — wants system status, budget, uptime"""

    result = await complete(
        messages=[{"role": "user", "content": user_message}],
        system=system_prompt,
        route="intent_classifier",
        max_tokens=128,
        temperature=0.0,
    )

    import json as json_mod
    import re as re_mod
    try:
        text = result["text"].strip()
        # Strip markdown fences if Haiku wraps the JSON
        fence_match = re_mod.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re_mod.DOTALL)
        if fence_match:
            text = fence_match.group(1)
        parsed = json_mod.loads(text)
        return {
            "intent": parsed.get("intent", "chat"),
            "confidence": parsed.get("confidence", 0.5),
            "model": result["model"],
            "tokens": result["input_tokens"] + result["output_tokens"],
        }
    except (json_mod.JSONDecodeError, KeyError):
        logger.warning("Intent parse failed, defaulting to 'chat': %s", result["text"])
        return {
            "intent": "chat",
            "confidence": 0.0,
            "model": result["model"],
            "tokens": result["input_tokens"] + result["output_tokens"],
        }
