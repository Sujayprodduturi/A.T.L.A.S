"""ATLAS v4 — Monthly token spend tracker.

Tracks cumulative input/output tokens per model per calendar month.
Persists to .budget/current_month.json. Warns at configurable threshold.
No hard stop — warning only.
"""

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

import config

logger = logging.getLogger("atlas.budget")

# Pricing per million tokens (input, output)
_PRICING: dict[str, tuple[float, float]] = {
    "claude-sonnet-5": (2.0, 10.0),       # Intro pricing through Aug 31 2026
    "claude-haiku-4-5-20251001": (1.0, 5.0),
}

# Fallback pricing for unknown models
_DEFAULT_PRICING: tuple[float, float] = (3.0, 15.0)


class BudgetTracker:
    """Thread-safe monthly spend tracker."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data: dict = {}
        self._file: Path = config.BUDGET_DIR / "current_month.json"
        self._load()

    def _load(self):
        """Load spend data from disk."""
        config.BUDGET_DIR.mkdir(parents=True, exist_ok=True)
        current_month = datetime.now(timezone.utc).strftime("%Y-%m")

        if self._file.exists():
            try:
                raw = json.loads(self._file.read_text(encoding="utf-8"))
                if raw.get("month") == current_month:
                    self._data = raw
                    return
            except (json.JSONDecodeError, KeyError):
                pass

        # New month or corrupted file
        self._data = {
            "month": current_month,
            "models": {},
            "total_cost_usd": 0.0,
            "warning_triggered": False,
        }
        self._save()

    def _save(self):
        """Persist to disk."""
        try:
            self._file.write_text(
                json.dumps(self._data, indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            logger.error("Failed to save budget data: %s", e)

    def record_usage(self, model: str, input_tokens: int, output_tokens: int):
        """Record token usage for a model call. Returns current total spend."""
        input_price, output_price = _PRICING.get(model, _DEFAULT_PRICING)
        cost = (input_tokens * input_price + output_tokens * output_price) / 1_000_000

        with self._lock:
            # Check if month rolled over
            current_month = datetime.now(timezone.utc).strftime("%Y-%m")
            if self._data.get("month") != current_month:
                self._data = {
                    "month": current_month,
                    "models": {},
                    "total_cost_usd": 0.0,
                    "warning_triggered": False,
                }

            # Update model-level stats
            if model not in self._data["models"]:
                self._data["models"][model] = {
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cost_usd": 0.0,
                    "calls": 0,
                }

            entry = self._data["models"][model]
            entry["input_tokens"] += input_tokens
            entry["output_tokens"] += output_tokens
            entry["cost_usd"] += cost
            entry["calls"] += 1

            self._data["total_cost_usd"] += cost
            total = self._data["total_cost_usd"]

            # Check warning threshold
            if total >= config.MONTHLY_BUDGET_WARNING and not self._data["warning_triggered"]:
                self._data["warning_triggered"] = True
                logger.warning(
                    "BUDGET WARNING: Monthly spend $%.2f exceeds $%.2f threshold",
                    total,
                    config.MONTHLY_BUDGET_WARNING,
                )

            self._save()
            return total

    def get_summary(self) -> dict:
        """Return current month spend summary."""
        with self._lock:
            return {
                "month": self._data.get("month"),
                "total_cost_usd": round(self._data.get("total_cost_usd", 0), 4),
                "warning_threshold": config.MONTHLY_BUDGET_WARNING,
                "warning_triggered": self._data.get("warning_triggered", False),
                "models": {
                    model: {
                        "calls": stats["calls"],
                        "input_tokens": stats["input_tokens"],
                        "output_tokens": stats["output_tokens"],
                        "cost_usd": round(stats["cost_usd"], 4),
                    }
                    for model, stats in self._data.get("models", {}).items()
                },
            }


# ─── Singleton ───
tracker = BudgetTracker()
