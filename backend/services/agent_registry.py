"""ATLAS v5 — Agent status registry.

Central, thread-safe registry of every node in the agent topology.
Services report state changes here; the frontend polls GET /agents/live
(and receives ws pushes) to render the topology, hover briefs, and
drill-downs with real data.

States: online | thinking | standby | offline
"""

import asyncio
import logging
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional

logger = logging.getLogger("atlas.registry")

IST = timezone(timedelta(hours=5, minutes=30))

# Static identity per node — descriptions mirror the v5 design briefs.
_STATIC = {
    "mail": {
        "name": "Mail",
        "layer": "L3",
        "title": "MAIL · GMAIL SENSOR",
        "brief": "Reads unread Gmail threads and ranks them against your Email Rules. "
                 "Priority items surface in the right column automatically.",
    },
    "cal": {
        "name": "Calendar",
        "layer": "L3",
        "title": "CALENDAR · GOOGLE SENSOR",
        "brief": "Watches your day, protects focus blocks, and alerts 30 minutes "
                 "before anything that needs preparation.",
    },
    "news": {
        "name": "News · Web",
        "layer": "L3",
        "title": "NEWS · WEB SENSOR",
        "brief": "Polls startup and competitor sources every 15 minutes, filtering "
                 "against your vault context for relevance.",
    },
    "intel": {
        "name": "Intel",
        "layer": "L2",
        "title": "INTEL SCANNER · HAIKU 4.5",
        "brief": "Cross-references competitor signals — pivots, launches, key hires — "
                 "and flags anything that touches your roadmap.",
    },
    "triage": {
        "name": "Triage",
        "layer": "L2",
        "title": "INBOX TRIAGE · HAIKU 4.5",
        "brief": "Ranks unread mail by your importance rules, drafting replies for "
                 "anything that matches a known pattern.",
    },
    "brief": {
        "name": "Brief",
        "layer": "L2",
        "title": "BRIEF COMPOSER · SONNET 5",
        "brief": "Weaves signals — mail, calendar, intel, news — into a two-minute "
                 "spoken brief, on schedule or on demand.",
    },
    "core": {
        "name": "ATLAS",
        "layer": "L1",
        "title": "ATLAS CORE · SONNET 5",
        "brief": "The reasoning core. Routes work to agents, holds context from the "
                 "vault, and decides what deserves your attention.",
    },
    "vox": {
        "name": "Voice",
        "layer": "L0",
        "title": "VOICE · TTS / STT LAYER",
        "brief": "Speaks through Kokoro TTS and takes dictation via Wispr Flow or the "
                 "built-in mic. Interrupts by voice only for urgent items.",
    },
    "dispatch": {
        "name": "Actions",
        "layer": "L0",
        "title": "ACTIONS · MCP ROUTER",
        "brief": "Executes approved tool calls — send mail, mark read, create events. "
                 "Everything is logged and reversible.",
    },
    "library": {
        "name": "Knowledge",
        "layer": "L0",
        "title": "KNOWLEDGE · LOCAL VAULT",
        "brief": "Your local filesystem vault — context, rules, priorities, reply "
                 "patterns. Everything ATLAS knows about you lives here, on your machine.",
    },
}

_MAX_LINES = 8


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentRegistry:
    """Thread-safe live status for every topology node."""

    def __init__(self):
        self._lock = threading.Lock()
        self._ws_manager = None
        self._agents: dict[str, dict] = {}
        for aid, meta in _STATIC.items():
            self._agents[aid] = {
                "id": aid,
                **meta,
                "state": "online",
                "detail": "",       # first small line on the node card
                "sub": "",          # second small line on the node card
                "progress": None,    # 0-100 while thinking
                "badge": None,       # small badge (actuators)
                "stats": [],         # [["LABEL", "value"], ...] — hover brief
                "lines": [],         # recent activity — drill-down rows
                "last_update": _now_iso(),
            }

    def attach_ws(self, ws_manager):
        self._ws_manager = ws_manager

    def update(
        self,
        agent_id: str,
        state: Optional[str] = None,
        detail: Optional[str] = None,
        sub: Optional[str] = None,
        progress: Optional[float] = None,
        badge: Optional[str] = "__keep__",
        stats: Optional[list] = None,
        line: Optional[str] = None,
    ):
        """Merge updates into an agent record and broadcast the change."""
        with self._lock:
            agent = self._agents.get(agent_id)
            if not agent:
                logger.warning("Unknown agent id: %s", agent_id)
                return
            if state is not None:
                agent["state"] = state
                if state != "thinking":
                    agent["progress"] = None
            if detail is not None:
                agent["detail"] = detail
            if sub is not None:
                agent["sub"] = sub
            if progress is not None:
                agent["progress"] = max(0, min(100, progress))
            if badge != "__keep__":
                agent["badge"] = badge
            if stats is not None:
                agent["stats"] = stats
            if line:
                stamp = datetime.now(IST).strftime("%H:%M")
                agent["lines"].insert(0, f"{stamp} · {line}")
                del agent["lines"][_MAX_LINES:]
            agent["last_update"] = _now_iso()
            snapshot = dict(agent)

        self._broadcast(snapshot)

    def add_line(self, agent_id: str, line: str):
        self.update(agent_id, line=line)

    def get_all(self) -> dict:
        with self._lock:
            agents = {aid: dict(a) for aid, a in self._agents.items()}
        online = sum(1 for a in agents.values() if a["state"] in ("online", "standby"))
        thinking = sum(1 for a in agents.values() if a["state"] == "thinking")
        return {
            "agents": agents,
            "online": online + thinking,
            "thinking": thinking,
        }

    def _broadcast(self, agent_snapshot: dict):
        """Push the update over WebSocket if an event loop is available."""
        if not self._ws_manager:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._ws_manager.broadcast({
                "event": "agent_update",
                "data": agent_snapshot,
            }))
        except RuntimeError:
            pass  # No running loop (called from a worker thread) — poll picks it up


# ─── Singleton ───
registry = AgentRegistry()
