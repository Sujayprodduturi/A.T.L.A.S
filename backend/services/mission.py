"""ATLAS v5 — Mission metrics from the vault.

MVP mission clock (Day N / 90), validation-interview progress, and open
decisions all live in human-editable vault markdown. Files are created
with templates on first run so the dashboard is never empty.

  08 - ATLAS/Validation.md      — `- [x]` per completed interview
  08 - ATLAS/Open Decisions.md  — `- [ ]` per open decision (add `urgent`)
"""

import logging
import re
from datetime import date, datetime, timezone, timedelta

import config
from services import vault as vault_service

logger = logging.getLogger("atlas.mission")

IST = timezone(timedelta(hours=5, minutes=30))

MVP_START = date(2026, 7, 9)
MVP_DAYS = 90

VALIDATION_FILE = config.ATLAS_BRAIN_DIR / "Validation.md"
DECISIONS_FILE = config.ATLAS_BRAIN_DIR / "Open Decisions.md"

_VALIDATION_TEMPLATE = """# Validation — Customer Interviews

Target: 20

> One line per interview. Check the box when the interview is done.
> ATLAS reads this file for the VALIDATION ring on the dashboard.

## Interviews

- [ ] (example) Founder intro — schedule via warm intro
"""

_DECISIONS_TEMPLATE = """# Open Decisions

> One line per decision awaiting you. Check the box when decided,
> then move the record to the main Decision Log.
> Add the word `urgent` to a line to flag it on the dashboard.

- [ ] (example) Pick MVP pricing model — due soon
"""


def _ensure_files():
    try:
        config.ATLAS_BRAIN_DIR.mkdir(parents=True, exist_ok=True)
        if not VALIDATION_FILE.exists():
            VALIDATION_FILE.write_text(_VALIDATION_TEMPLATE, encoding="utf-8")
            logger.info("Created template: %s", VALIDATION_FILE.name)
        if not DECISIONS_FILE.exists():
            DECISIONS_FILE.write_text(_DECISIONS_TEMPLATE, encoding="utf-8")
            logger.info("Created template: %s", DECISIONS_FILE.name)
    except Exception as e:
        logger.error("Mission file init failed: %s", e)


def get_mission() -> dict:
    """Full mission snapshot for the dashboard."""
    _ensure_files()

    today = datetime.now(IST).date()
    day = (today - MVP_START).days
    week = max(1, day // 7 + 1)
    remaining = max(0, MVP_DAYS - day)

    # ── Validation ──
    target, done, scheduled = 20, 0, 0
    text = vault_service.read_file("08 - ATLAS/Validation.md") or ""
    m = re.search(r"^Target:\s*(\d+)", text, re.MULTILINE)
    if m:
        target = int(m.group(1))
    # Ignore template example lines
    real_lines = [ln for ln in text.splitlines() if "(example)" not in ln]
    done = sum(1 for ln in real_lines if re.match(r"\s*- \[x\]", ln, re.IGNORECASE))
    scheduled = sum(1 for ln in real_lines if re.match(r"\s*- \[ \]", ln))

    # ── Open decisions ──
    open_count, urgent_count = 0, 0
    dtext = vault_service.read_file("08 - ATLAS/Open Decisions.md") or ""
    for ln in dtext.splitlines():
        if "(example)" in ln:
            continue
        if re.match(r"\s*- \[ \]", ln):
            open_count += 1
            if "urgent" in ln.lower():
                urgent_count += 1

    on_track = done >= (day / MVP_DAYS) * target * 0.5 if day > 0 else True

    return {
        "day": day,
        "total_days": MVP_DAYS,
        "week": week,
        "d_minus": remaining,
        "on_track": on_track,
        "validation": {"done": done, "target": target, "scheduled": scheduled},
        "decisions": {"open": open_count, "urgent": urgent_count},
    }
