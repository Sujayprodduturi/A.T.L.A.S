"""ATLAS v5 — Scheduled task registry (extensible).

Scheduled tasks (like Daily Morning Brief, Weekly Council Review, Event Scanner
Briefing) are managed by Cowork or other automations that write their output
to dated vault files. ATLAS reads a registry from
`08 - ATLAS/Scheduled Tasks.md` and can:

  1. list the known tasks
  2. fuzzy-match a user's phrase to a task (Haiku)
  3. find today's output for a task (glob by date)
  4. return the content, or say "not run yet" honestly

Adding a new task: edit `Scheduled Tasks.md` in the vault — no code change
needed. Each task has: aliases, output-path pattern with {date}, and a short
description.
"""

import json
import logging
import re
from datetime import date, datetime, timezone, timedelta
from typing import Optional

import config
from services import llm

logger = logging.getLogger("atlas.scheduled_tasks")

IST = timezone(timedelta(hours=5, minutes=30))

REGISTRY_PATH = config.ATLAS_BRAIN_DIR / "Scheduled Tasks.md"

_REGISTRY_TEMPLATE = """# Scheduled Tasks

Registry of scheduled tasks ATLAS knows about. When you ask "what's my [name]"
or "run [name]", ATLAS looks up the task here, finds today's output file, and
reads it back to you.

**Format** for each entry:
- H2 heading with the task name
- `aliases:` — comma-separated phrases users might say
- `output:` — path relative to the vault root, with `{date}` where the date
  goes. Date format is `YYYY-MM-DD`.
- `frequency:` — daily | weekly | monthly | ad-hoc
- `description:` — one-line summary

---

## Daily Morning Brief
- aliases: morning brief, daily brief, today's brief, brief me
- output: 07 - Daily Briefs/Morning Brief - {date}.md
- frequency: daily
- description: Overnight signals distilled into a spoken brief — inbox, calendar, intel.

## Weekly Council Review
- aliases: weekly review, council review, sunday review, weekly council
- output: 06 - Productivity/Weekly Reviews/{date} Weekly Review.md
- frequency: weekly
- description: Sunday-evening review — what shipped, what stalled, what's next.

## Event Scanner Briefing
- aliases: event scan, event briefing, event scanner, networking events, events this week
- output: 06 - Productivity/Event Scans/Event Scan - {date}.md
- frequency: daily
- description: Scans for relevant events in Bangalore + relevant hubs this week.
"""


def _ensure_registry():
    try:
        config.ATLAS_BRAIN_DIR.mkdir(parents=True, exist_ok=True)
        if not REGISTRY_PATH.exists():
            REGISTRY_PATH.write_text(_REGISTRY_TEMPLATE, encoding="utf-8")
            logger.info("Created scheduled-task registry: %s", REGISTRY_PATH.name)
    except Exception as e:
        logger.error("Registry init failed: %s", e)


def _parse_registry() -> list[dict]:
    """Parse Scheduled Tasks.md into structured entries."""
    _ensure_registry()
    try:
        text = REGISTRY_PATH.read_text(encoding="utf-8")
    except Exception as e:
        logger.error("Registry read failed: %s", e)
        return []

    # Split at H2 sections, skip the intro
    sections = re.split(r"^##\s+", text, flags=re.MULTILINE)[1:]
    tasks = []
    for section in sections:
        lines = section.splitlines()
        if not lines:
            continue
        name = lines[0].strip()
        if not name:
            continue

        entry: dict = {
            "name": name,
            "aliases": [name.lower()],
            "output": None,
            "frequency": "ad-hoc",
            "description": "",
        }
        for line in lines[1:]:
            m = re.match(r"^\s*-\s*(\w+):\s*(.+)$", line)
            if not m:
                continue
            key, value = m.group(1).lower(), m.group(2).strip()
            if key == "aliases":
                entry["aliases"] = [a.strip().lower() for a in value.split(",") if a.strip()]
                entry["aliases"].append(name.lower())
            elif key in ("output", "frequency", "description"):
                entry[key] = value

        if entry["output"]:
            tasks.append(entry)
    return tasks


def list_tasks() -> list[dict]:
    return _parse_registry()


def _resolve_output(task: dict, when: Optional[date] = None) -> dict:
    """Resolve a task's output file for the given date (defaults to today IST).

    Returns:
      {"exists": True, "path": <str>, "content": <str>, "date": <str>}
      {"exists": False, "expected_path": <str>, "date": <str>,
       "most_recent": <str or None>}
    """
    when = when or datetime.now(IST).date()
    date_str = when.isoformat()
    pattern = task["output"].replace("{date}", date_str)
    full_path = config.VAULT_ROOT / pattern

    result = {"date": date_str, "expected_path": str(full_path.relative_to(config.VAULT_ROOT))}
    if full_path.exists():
        try:
            content = full_path.read_text(encoding="utf-8")
        except Exception as e:
            return {"exists": False, "error": f"read failed: {e}", **result}
        return {"exists": True, "path": result["expected_path"],
                "content": content, "date": date_str}

    # Find most-recent output for this task (walk the parent dir for the pattern)
    parent = full_path.parent
    glob_pattern = full_path.name.replace(date_str, "*")
    most_recent = None
    if parent.exists():
        candidates = sorted(parent.glob(glob_pattern), reverse=True)
        if candidates:
            most_recent = str(candidates[0].relative_to(config.VAULT_ROOT))

    return {"exists": False, "most_recent": most_recent, **result}


def get_today(task: dict) -> dict:
    return _resolve_output(task)


async def match_task(phrase: str) -> dict:
    """Fuzzy-match a phrase to a scheduled task using Haiku. Returns:
      {"task": {...}, "confidence": 0..1}     — best match
      {"task": None, "candidates": [...]}     — no confident match
    """
    tasks = _parse_registry()
    if not tasks:
        return {"task": None, "candidates": [], "reason": "no tasks registered"}

    numbered = "\n".join(
        f"{i + 1}. {t['name']} — {t['description']} (aliases: {', '.join(t['aliases'][:5])})"
        for i, t in enumerate(tasks)
    )
    system = (
        "You are ATLAS's scheduled-task matcher. Given a user phrase and a "
        "numbered list of SCHEDULED TASKS, pick which task the user means. "
        'Respond with ONLY JSON: {"n": <task number, 0 if none>, '
        '"confidence": <0.0-1.0>}. Match by intent — "give me the brief" → '
        "Daily Morning Brief; \"what events are on\" → Event Scanner Briefing."
    )
    prompt = f"## Scheduled tasks\n{numbered}\n\n## User phrase\n{phrase!r}"

    try:
        result = await llm.complete(
            messages=[{"role": "user", "content": prompt}],
            system=system,
            route="intent_classifier",
            max_tokens=64,
            temperature=0.0,
        )
        text = result["text"].strip()
        fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if fence:
            text = fence.group(1)
        parsed = json.loads(text)
        n = int(parsed.get("n", 0))
        conf = float(parsed.get("confidence", 0.0))
        if 1 <= n <= len(tasks):
            return {"task": tasks[n - 1], "confidence": conf, "all": tasks}
        return {"task": None, "candidates": tasks, "confidence": conf}
    except Exception as e:
        logger.warning("scheduled_task match failed: %s", e)
        return {"task": None, "candidates": tasks, "confidence": 0.0}
