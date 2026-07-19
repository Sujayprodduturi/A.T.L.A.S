"""ATLAS v5 — tasks.md reader/writer.

Source of truth: `00 - Context/tasks.md` in the vault. The file lives at project-
level scope (all Claude Cowork sessions read/write it), so ATLAS treats it as
the authoritative to-do list. Sections are HIGH / MEDIUM / LOW.

Contract (per the file itself):
  Format: `- [ ] **Task name** — Description. *(added YYYY-MM-DD)*`
  When done, DELETE the line entirely. Never check it off.
"""

import hashlib
import logging
import re
from datetime import date
from pathlib import Path
from typing import Optional

import config
from services import llm

logger = logging.getLogger("atlas.tasks_file")

TASKS_PATH = config.VAULT_ROOT / "00 - Context" / "tasks.md"

_SECTION_RE = re.compile(r"^##\s+(HIGH|MEDIUM|LOW)\s*$", re.MULTILINE)
_TASK_RE = re.compile(
    r"^-\s+\[ \]\s+\*\*(?P<title>[^*]+?)\*\*\s*"
    r"(?:—|-)?\s*(?P<desc>.*?)"
    r"(?:\s*\*\(added\s+(?P<added>\d{4}-\d{2}-\d{2})\)\*)?\s*$"
)


def _task_id(section: str, title: str) -> str:
    h = hashlib.sha1(f"{section}|{title}".encode("utf-8")).hexdigest()[:8]
    return f"t-{h}"


def read_tasks() -> list[dict]:
    """Parse tasks.md into structured entries, ordered as they appear."""
    if not TASKS_PATH.exists():
        return []
    try:
        text = TASKS_PATH.read_text(encoding="utf-8")
    except Exception as e:
        logger.error("Failed to read tasks.md: %s", e)
        return []

    section = None
    tasks = []
    for raw in text.splitlines():
        line = raw.rstrip()
        m = _SECTION_RE.match(line)
        if m:
            section = m.group(1)
            continue
        if not section:
            continue
        tm = _TASK_RE.match(line)
        if not tm:
            continue
        title = tm.group("title").strip()
        desc = (tm.group("desc") or "").strip().rstrip(".")
        added = tm.group("added")
        tasks.append({
            "id": _task_id(section, title),
            "section": section,
            "priority": section,
            "title": title,
            "description": desc,
            "added": added,
            "raw": line,
        })
    return tasks


def complete_task(task_id: str) -> Optional[dict]:
    """Remove the task's line from tasks.md. Returns the removed task dict or None."""
    tasks = read_tasks()
    target = next((t for t in tasks if t["id"] == task_id), None)
    if not target:
        return None
    return _delete_line(target)


def _delete_line(task: dict) -> Optional[dict]:
    try:
        text = TASKS_PATH.read_text(encoding="utf-8")
    except Exception as e:
        logger.error("Read failed during delete: %s", e)
        return None

    lines = text.splitlines(keepends=True)
    new_lines = []
    removed = False
    for line in lines:
        if not removed and line.rstrip() == task["raw"]:
            removed = True
            continue
        new_lines.append(line)

    if not removed:
        logger.warning("Task line not found for %s", task["title"])
        return None

    _stamp_and_write("".join(new_lines))
    logger.info("Deleted task from tasks.md: %s", task["title"])
    return task


def add_task(title: str, description: str, priority: str) -> dict:
    """Append a task to the given section (HIGH/MEDIUM/LOW)."""
    priority = priority.upper()
    if priority not in ("HIGH", "MEDIUM", "LOW"):
        priority = "MEDIUM"

    today = date.today().isoformat()
    clean_desc = description.strip().rstrip(".")
    line = f"- [ ] **{title}** — {clean_desc}. *(added {today})*"

    text = TASKS_PATH.read_text(encoding="utf-8") if TASKS_PATH.exists() else ""
    section_header = f"## {priority}"
    idx = text.find(section_header)
    if idx < 0:
        text = (text.rstrip() + f"\n\n{section_header}\n\n{line}\n").lstrip()
    else:
        # Insert the new line right after the section's blank spacing
        rest_start = idx + len(section_header)
        # Move past the newline right after the heading
        newline = text.find("\n", rest_start)
        if newline < 0:
            text = text + f"\n\n{line}\n"
        else:
            # Insert as the last entry of this section (before the next `## ` or EOF)
            next_section = text.find("\n## ", newline)
            if next_section < 0:
                # append at the end of the file (respect trailing footer if any)
                footer_idx = text.rfind("\n---")
                if footer_idx > newline:
                    text = text[:footer_idx].rstrip() + f"\n{line}\n\n" + text[footer_idx:]
                else:
                    text = text.rstrip() + f"\n{line}\n"
            else:
                text = text[:next_section].rstrip() + f"\n{line}\n\n" + text[next_section:].lstrip("\n")

    _stamp_and_write(text)
    logger.info("Added task to tasks.md (%s): %s", priority, title)
    return {
        "id": _task_id(priority, title),
        "section": priority,
        "priority": priority,
        "title": title,
        "description": clean_desc,
        "added": today,
    }


def _stamp_and_write(text: str) -> None:
    today = date.today().isoformat()
    # Update `updated: YYYY-MM-DD` in the frontmatter
    text = re.sub(r"^updated:\s*\d{4}-\d{2}-\d{2}\s*$", f"updated: {today}",
                  text, count=1, flags=re.MULTILINE)
    # Update the "Last updated" footer line
    text = re.sub(r"\*Last updated:\s*\d{4}-\d{2}-\d{2}\*",
                  f"*Last updated: {today}*", text, count=1)
    try:
        TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
        TASKS_PATH.write_text(text, encoding="utf-8")
    except Exception as e:
        logger.error("tasks.md write failed: %s", e)


async def match_task(phrase: str) -> dict:
    """Fuzzy-match a user phrase (e.g. 'the twitter one') to an open task.

    Returns:
      {"task": {...}, "confidence": 0.0-1.0}     — best match
      {"task": None, "candidates": [...]}         — no confident match
    """
    tasks = read_tasks()
    if not tasks:
        return {"task": None, "candidates": [], "reason": "no open tasks"}

    numbered = "\n".join(f"{i + 1}. [{t['priority']}] {t['title']} — {t['description'][:80]}"
                        for i, t in enumerate(tasks))
    system = (
        "You are ATLAS's task matcher. Given a user phrase and a numbered list of "
        "OPEN TASKS, decide which single task the user means. Respond with ONLY a "
        'JSON object (no markdown): {"n": <task number, or 0 if no match>, '
        '"confidence": <0.0-1.0>}. If the phrase clearly refers to none of the '
        "tasks, return n=0. Match by intent, not just keywords."
    )
    prompt = f"## Open tasks\n{numbered}\n\n## User phrase\n{phrase!r}"

    try:
        result = await llm.complete(
            messages=[{"role": "user", "content": prompt}],
            system=system,
            route="intent_classifier",
            max_tokens=128,
            temperature=0.0,
        )
        import json as _json
        text = result["text"].strip()
        fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if fence:
            text = fence.group(1)
        parsed = _json.loads(text)
        n = int(parsed.get("n", 0))
        conf = float(parsed.get("confidence", 0.0))
        if 1 <= n <= len(tasks):
            return {"task": tasks[n - 1], "confidence": conf, "all": tasks}
        return {"task": None, "candidates": tasks, "confidence": conf}
    except Exception as e:
        logger.warning("Task match failed: %s", e)
        return {"task": None, "candidates": tasks, "confidence": 0.0}
