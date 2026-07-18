"""ATLAS v4 — Managed Agents bridge.

Direct HTTP calls to the Anthropic Managed Agents API.
Replicates the core functionality of managed-agents-mcp/server.py
without the MCP subprocess overhead.

Uses the same ANTHROPIC_API_KEY from config.
"""

import json
import logging
from datetime import datetime
from typing import Optional

import httpx

import config

logger = logging.getLogger("atlas.agents")

API_BASE = "https://api.anthropic.com/v1"
BETA_HEADER = "managed-agents-2026-04-01"


def _headers() -> dict:
    """Build auth headers for the Managed Agents API."""
    if not config.ANTHROPIC_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY not set — cannot call Managed Agents API")
    return {
        "x-api-key": config.ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "anthropic-beta": BETA_HEADER,
        "content-type": "application/json",
    }


def _fmt_dt(iso: Optional[str]) -> str:
    """Format ISO datetime to human-readable."""
    if not iso:
        return "—"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        return iso


async def list_agents(limit: int = 20) -> list[dict]:
    """List all managed agents in the workspace."""
    async with httpx.AsyncClient(base_url=API_BASE, headers=_headers(), timeout=30.0) as c:
        r = await c.get("/agents", params={"limit": limit})
        r.raise_for_status()
        data = r.json()

    agents = data.get("data", [])
    logger.info("Listed %d managed agents", len(agents))
    return agents


async def get_agent(agent_id: str) -> dict:
    """Get details for a specific agent."""
    async with httpx.AsyncClient(base_url=API_BASE, headers=_headers(), timeout=30.0) as c:
        r = await c.get(f"/agents/{agent_id}")
        r.raise_for_status()
        return r.json()


async def list_sessions(agent_id: Optional[str] = None, limit: int = 10) -> list[dict]:
    """List recent sessions, optionally filtered by agent."""
    params: dict = {"limit": limit}
    if agent_id:
        params["agent_id"] = agent_id

    async with httpx.AsyncClient(base_url=API_BASE, headers=_headers(), timeout=30.0) as c:
        r = await c.get("/sessions", params=params)
        r.raise_for_status()
        data = r.json()

    return data.get("data", [])


async def get_session(session_id: str) -> dict:
    """Get full details of a specific session."""
    async with httpx.AsyncClient(base_url=API_BASE, headers=_headers(), timeout=30.0) as c:
        r = await c.get(f"/sessions/{session_id}")
        r.raise_for_status()
        return r.json()


async def read_session_output(session_id: str, limit: int = 50) -> list[dict]:
    """Read events/messages from a session."""
    async with httpx.AsyncClient(base_url=API_BASE, headers=_headers(), timeout=30.0) as c:
        r = await c.get(
            f"/sessions/{session_id}/events",
            params={"limit": limit},
        )
        r.raise_for_status()
        data = r.json()

    return data.get("data", [])


async def trigger_run(agent_id: str, environment_id: str, message: str) -> dict:
    """Create a new session and send an initial message to trigger the agent.

    Returns dict with session_id and status.
    """
    async with httpx.AsyncClient(base_url=API_BASE, headers=_headers(), timeout=60.0) as c:
        # Step 1: Create session
        session_resp = await c.post(
            "/sessions",
            json={
                "agent": agent_id,
                "environment_id": environment_id,
            },
        )
        session_resp.raise_for_status()
        session = session_resp.json()
        session_id = session["id"]
        logger.info("Created session %s for agent %s", session_id, agent_id)

        # Step 2: Send initial message
        msg_resp = await c.post(
            f"/sessions/{session_id}/events",
            json={
                "events": [
                    {
                        "type": "user.message",
                        "content": [{"type": "text", "text": message}],
                    }
                ]
            },
        )
        msg_resp.raise_for_status()
        logger.info("Triggered run for session %s", session_id)

    return {
        "session_id": session_id,
        "agent_id": agent_id,
        "environment_id": environment_id,
        "status": "triggered",
        "message": message[:200],
    }


async def list_environments(limit: int = 20) -> list[dict]:
    """List all environments configured for managed agents."""
    async with httpx.AsyncClient(base_url=API_BASE, headers=_headers(), timeout=30.0) as c:
        r = await c.get("/environments", params={"limit": limit})
        r.raise_for_status()
        data = r.json()

    return data.get("data", [])


async def quick_status() -> list[dict]:
    """Quick status check — each agent with its latest session info."""
    agents = await list_agents(limit=50)
    results = []

    for a in agents:
        if a.get("archived_at"):
            continue

        agent_id = a["id"]
        entry = {
            "agent_id": agent_id,
            "name": a.get("name", "Unnamed"),
            "model": a.get("model", "—"),
            "description": a.get("description", ""),
        }

        # Get latest session
        sessions = await list_sessions(agent_id=agent_id, limit=1)
        if sessions:
            latest = sessions[0]
            entry["latest_session"] = {
                "session_id": latest["id"],
                "status": latest.get("status", "unknown"),
                "created_at": _fmt_dt(latest.get("created_at")),
            }
        else:
            entry["latest_session"] = None

        results.append(entry)

    logger.info("Quick status: %d active agents", len(results))
    return results


async def find_agent_by_name(name: str) -> Optional[dict]:
    """Find an agent by name (case-insensitive partial match).

    Used by convenience routes like /agents/run/intel to resolve
    agent names without requiring the full agent ID.
    """
    agents = await list_agents(limit=50)
    name_lower = name.lower()

    for a in agents:
        if a.get("archived_at"):
            continue
        agent_name = (a.get("name") or "").lower()
        if name_lower in agent_name or agent_name in name_lower:
            return a

    return None
