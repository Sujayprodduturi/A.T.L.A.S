"""ATLAS v4 — Scheduled tasks bridge.

Replicates Cowork scheduled task prompts locally using the LLM service.
Each task is a named prompt template that runs through Sonnet with vault context.

Tasks:
  morning_brief  — Priorities + calendar + inbox summary
  evening_digest — Day recap + tomorrow's priorities
  inbox_triage   — Classify and summarize unread emails
  news_scan      — Quick scan of relevant AI/startup news
"""

import logging
from datetime import datetime
from typing import Optional

from services import llm
from services import vault as vault_service

logger = logging.getLogger("atlas.tasks")

# ─── Task prompt templates ───
# {vault_context}, {date}, {time} are replaced at runtime.

TASK_PROMPTS = {
    "morning_brief": """Generate Sujay's morning brief for {date}.

## What to include
1. **Priority items** — top 3-5 from Priorities.md that need action today
2. **Calendar** — today's events with times (IST) and prep notes
3. **Inbox** — unread email count and any urgent items
4. **Budget** — current monthly API spend

## Vault context
{vault_context}

## Format
Start with a one-line greeting (time-aware, concise). Then structured sections.
Keep it under 200 words. Be actionable — "Review X before 2pm call" not "You have a meeting."
""",

    "evening_digest": """Generate Sujay's evening digest for {date}.

## What to include
1. **Day summary** — what got done based on any vault changes
2. **Unresolved** — items from morning priorities still open
3. **Tomorrow** — top 3 priorities for tomorrow
4. **Budget** — today's API spend

## Vault context
{vault_context}

## Format
Concise. Under 150 words. Tone: winding down, not urgent.
""",

    "inbox_triage": """Triage Sujay's unread emails.

## What to do
For each unread email, classify as:
- **Urgent** — needs reply today
- **Review** — read but no rush
- **Skip** — newsletters, notifications, can wait

## Format
Group by classification. For urgent items, draft a 1-line suggested response.
Keep it under 200 words total.
""",

    "news_scan": """Quick scan of AI infrastructure and startup news relevant to Sujay's work.

## Context
Sujay is building Cureo — a smart knowledge library for AI agents. He tracks:
- AI agent infrastructure (orchestration, memory, governance)
- Enterprise AI adoption
- Competitor moves (LangChain, LlamaIndex, Mem0, Zep, etc.)
- Anthropic product updates

## Vault context
{vault_context}

## Format
3-5 bullet items. Each: headline + one-line "why it matters to Cureo."
Under 150 words.
""",
}


# Which topology node each task lights up while running
_TASK_AGENT = {
    "morning_brief": "brief",
    "evening_digest": "brief",
    "inbox_triage": "triage",
    "news_scan": "intel",
}


async def run_task(task_name: str) -> dict:
    """Run a named scheduled task and return the result.

    Returns dict with: task, text, model, tokens, timestamp.
    Raises ValueError for unknown task names.
    """
    if task_name not in TASK_PROMPTS:
        available = ", ".join(TASK_PROMPTS.keys())
        raise ValueError(f"Unknown task '{task_name}'. Available: {available}")

    from services.agent_registry import registry
    agent_id = _TASK_AGENT.get(task_name)

    if agent_id:
        registry.update(agent_id, state="thinking", progress=10,
                        detail=task_name.replace("_", " ").upper(),
                        line=f"Running {task_name.replace('_', ' ')}")

    # Build context
    vault_context = _build_vault_context()
    now = datetime.now()
    prompt = TASK_PROMPTS[task_name].format(
        vault_context=vault_context,
        date=now.strftime("%A, %B %d, %Y"),
        time=now.strftime("%I:%M %p IST"),
    )

    if agent_id:
        registry.update(agent_id, progress=40)

    # Run through Sonnet (freeform route for reasoning quality)
    try:
        result = await llm.complete(
            messages=[{"role": "user", "content": prompt}],
            system="You are ATLAS — Sujay's personal AI operations agent. Be concise and actionable.",
            route="freeform",
            max_tokens=1024,
        )
    except Exception:
        if agent_id:
            registry.update(agent_id, state="standby", detail="FAILED",
                            line=f"{task_name} failed")
        raise

    if agent_id:
        registry.update(
            agent_id, state="online", detail="ONLINE",
            sub=f"last · {now.strftime('%H:%M')}",
            stats=[["LAST RUN", now.strftime("%H:%M")],
                   ["TOKENS", str(result["input_tokens"] + result["output_tokens"])],
                   ["MODEL", "Sonnet 5"]],
            line=f"{task_name.replace('_', ' ')} completed",
        )

    logger.info(
        "Task '%s' completed: %d tokens, model=%s",
        task_name,
        result["input_tokens"] + result["output_tokens"],
        result["model"],
    )

    return {
        "task": task_name,
        "text": result["text"],
        "model": result["model"],
        "tokens": result["input_tokens"] + result["output_tokens"],
        "monthly_spend": result["monthly_spend"],
        "timestamp": now.isoformat(),
    }


def list_tasks() -> list[dict]:
    """Return metadata about all available scheduled tasks."""
    return [
        {"name": name, "description": prompt.split("\n")[0].strip()}
        for name, prompt in TASK_PROMPTS.items()
    ]


def _build_vault_context() -> str:
    """Gather vault context for task prompts."""
    sections = []

    priorities = vault_service.read_priorities()
    if priorities:
        sections.append(f"## Priorities.md\n{priorities}")

    context = vault_service.read_context()
    if context:
        sections.append(f"## Context.md\n{context}")

    if not sections:
        return "(Vault files not available)"

    return "\n\n---\n\n".join(sections)
