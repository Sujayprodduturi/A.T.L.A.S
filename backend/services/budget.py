"""ATLAS v4 — Monthly token spend tracker.

Tracks cumulative input/output tokens per model per calendar month,
plus per-day aggregates for the last 14 days (7-day sparkline).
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

# Pricing per million tokens: (input, output, cache_write, cache_read)
# Cache write is 1.25x input; cache read is 0.10x input (per Anthropic).
_PRICING: dict[str, tuple[float, float, float, float]] = {
    "claude-sonnet-5":              (3.00, 15.00, 3.75, 0.30),
    "claude-haiku-4-5-20251001":    (1.00,  5.00, 1.25, 0.10),
    "claude-opus-5-5":              (15.0, 75.00, 18.75, 1.50),
    "claude-opus-4-5":              (15.0, 75.00, 18.75, 1.50),
}

# Fallback pricing for unknown models — assume Sonnet-tier
_DEFAULT_PRICING: tuple[float, float, float, float] = (3.00, 15.00, 3.75, 0.30)

# Anthropic web-search server tool: $10 per 1,000 searches (billed separately
# from the tokens of the fetched content).
_WEB_SEARCH_COST_PER_REQUEST: float = 10.0 / 1000.0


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

        # New month or corrupted file — preserve daily history across rollover
        old_days = {}
        if self._file.exists():
            try:
                raw = json.loads(self._file.read_text(encoding="utf-8"))
                old_days = raw.get("days", {})
            except (json.JSONDecodeError, KeyError):
                pass

        self._data = {
            "month": current_month,
            "models": {},
            "total_cost_usd": 0.0,
            "warning_triggered": False,
            "days": old_days,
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

    def record_usage(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
    ):
        """Record token usage for a model call. Returns current total spend."""
        in_p, out_p, cw_p, cr_p = _PRICING.get(model, _DEFAULT_PRICING)
        # `input_tokens` from Anthropic excludes cached tokens — bill them separately.
        cost = (
            input_tokens * in_p
            + output_tokens * out_p
            + cache_creation_tokens * cw_p
            + cache_read_tokens * cr_p
        ) / 1_000_000

        with self._lock:
            # Check if month rolled over
            current_month = datetime.now(timezone.utc).strftime("%Y-%m")
            if self._data.get("month") != current_month:
                self._data = {
                    "month": current_month,
                    "models": {},
                    "total_cost_usd": 0.0,
                    "warning_triggered": False,
                    "days": self._data.get("days", {}),
                }

            # Update model-level stats
            if model not in self._data["models"]:
                self._data["models"][model] = {
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_creation_tokens": 0,
                    "cache_read_tokens": 0,
                    "cost_usd": 0.0,
                    "calls": 0,
                }

            entry = self._data["models"][model]
            entry["input_tokens"] += input_tokens
            entry["output_tokens"] += output_tokens
            entry["cache_creation_tokens"] = entry.get("cache_creation_tokens", 0) + cache_creation_tokens
            entry["cache_read_tokens"] = entry.get("cache_read_tokens", 0) + cache_read_tokens
            entry["cost_usd"] += cost
            entry["calls"] += 1

            self._data["total_cost_usd"] += cost
            total = self._data["total_cost_usd"]

            # Per-day aggregates (kept 14 days for the 7-day sparkline)
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            days = self._data.setdefault("days", {})
            day = days.setdefault(today, {"total": 0.0, "models": {}})
            day["total"] += cost
            day["models"][model] = day["models"].get(model, 0.0) + cost
            if len(days) > 14:
                for stale in sorted(days.keys())[:-14]:
                    days.pop(stale, None)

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

    def record_web_search(self, requests: int) -> float:
        """Record web-search server-tool usage. Returns current total spend."""
        if requests <= 0:
            return self._data.get("total_cost_usd", 0.0)
        cost = requests * _WEB_SEARCH_COST_PER_REQUEST

        with self._lock:
            current_month = datetime.now(timezone.utc).strftime("%Y-%m")
            if self._data.get("month") != current_month:
                self._data = {
                    "month": current_month,
                    "models": {},
                    "total_cost_usd": 0.0,
                    "warning_triggered": False,
                    "days": self._data.get("days", {}),
                }

            ws = self._data.setdefault("web_search", {"requests": 0, "cost_usd": 0.0})
            ws["requests"] += requests
            ws["cost_usd"] += cost

            self._data["total_cost_usd"] += cost
            total = self._data["total_cost_usd"]

            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            days = self._data.setdefault("days", {})
            day = days.setdefault(today, {"total": 0.0, "models": {}})
            day["total"] += cost
            day["models"]["web_search"] = day["models"].get("web_search", 0.0) + cost
            if len(days) > 14:
                for stale in sorted(days.keys())[:-14]:
                    days.pop(stale, None)

            if total >= config.MONTHLY_BUDGET_WARNING and not self._data["warning_triggered"]:
                self._data["warning_triggered"] = True
                logger.warning(
                    "BUDGET WARNING: Monthly spend $%.2f exceeds $%.2f threshold",
                    total, config.MONTHLY_BUDGET_WARNING,
                )

            self._save()
            logger.info("Web search: +%d requests ($%.4f), month total $%.4f",
                        requests, cost, total)
            return total

    def get_summary(self) -> dict:
        """Return current month spend summary."""
        with self._lock:
            return {
                "month": self._data.get("month"),
                "total_cost_usd": round(self._data.get("total_cost_usd", 0), 4),
                "warning_threshold": config.MONTHLY_BUDGET_WARNING,
                "warning_triggered": self._data.get("warning_triggered", False),
                "web_search": {
                    "requests": self._data.get("web_search", {}).get("requests", 0),
                    "cost_usd": round(self._data.get("web_search", {}).get("cost_usd", 0.0), 4),
                },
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

    def get_daily_series(self, n: int = 7) -> dict:
        """Return last-n-days spend series plus trend vs the n days before."""
        from datetime import timedelta

        with self._lock:
            days = dict(self._data.get("days", {}))

        today = datetime.now(timezone.utc).date()
        series = []
        for i in range(n - 1, -1, -1):
            d = (today - timedelta(days=i)).strftime("%Y-%m-%d")
            entry = days.get(d, {"total": 0.0, "models": {}})
            series.append({
                "date": d,
                "total": round(entry.get("total", 0.0), 4),
                "models": {m: round(c, 4) for m, c in entry.get("models", {}).items()},
            })

        window = sum(p["total"] for p in series)
        prev_window = 0.0
        for i in range(2 * n - 1, n - 1, -1):
            d = (today - timedelta(days=i)).strftime("%Y-%m-%d")
            prev_window += days.get(d, {}).get("total", 0.0)

        trend_pct = None
        if prev_window > 0:
            trend_pct = round((window - prev_window) / prev_window * 100)

        return {"series": series, "window_total": round(window, 4), "trend_pct": trend_pct}


# ─── Singleton ───
tracker = BudgetTracker()
