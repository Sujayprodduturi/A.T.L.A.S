"""ATLAS v4 — Managed Agents routes.

Exposes the Anthropic Managed Agents API through ATLAS's backend.
Convenience shortcuts for named agents (intel, news) plus general endpoints.
"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import agents_bridge

logger = logging.getLogger("atlas.routes.agents")

router = APIRouter(prefix="/agents", tags=["agents"])


# ─── Request models ───


class RunAgentRequest(BaseModel):
    agent_id: Optional[str] = None   # Direct ID — used if provided
    environment_id: Optional[str] = None
    message: str


# ─── Routes ───


@router.get("")
async def list_agents(limit: int = 20):
    """List all managed agents."""
    try:
        agents = await agents_bridge.list_agents(limit=limit)
        return {"agents": agents, "count": len(agents)}
    except Exception as e:
        logger.error("Failed to list agents: %s", e)
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/status")
async def agents_status():
    """Quick status dashboard — all agents with latest session info."""
    try:
        status = await agents_bridge.quick_status()
        return {"agents": status, "count": len(status)}
    except Exception as e:
        logger.error("Failed to get agent status: %s", e)
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/environments")
async def list_environments(limit: int = 20):
    """List all environments for managed agents."""
    try:
        envs = await agents_bridge.list_environments(limit=limit)
        return {"environments": envs, "count": len(envs)}
    except Exception as e:
        logger.error("Failed to list environments: %s", e)
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/sessions/{session_id}")
async def get_session(session_id: str):
    """Get details of a specific session."""
    try:
        session = await agents_bridge.get_session(session_id)
        return session
    except Exception as e:
        logger.error("Failed to get session %s: %s", session_id, e)
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/sessions/{session_id}/output")
async def get_session_output(session_id: str, limit: int = 50):
    """Read output/events from a session."""
    try:
        events = await agents_bridge.read_session_output(session_id, limit=limit)
        return {"events": events, "count": len(events)}
    except Exception as e:
        logger.error("Failed to read session output %s: %s", session_id, e)
        raise HTTPException(status_code=502, detail=str(e))


@router.post("/run/{name}")
async def run_agent_by_name(name: str, req: RunAgentRequest):
    """Trigger a managed agent by name (partial match).

    Convenience endpoint: POST /agents/run/intel, /agents/run/news, etc.
    If agent_id is provided in the body, uses that directly.
    Otherwise resolves the name from the URL path.
    """
    try:
        # Resolve agent
        if req.agent_id:
            agent_id = req.agent_id
        else:
            agent = await agents_bridge.find_agent_by_name(name)
            if not agent:
                raise HTTPException(
                    status_code=404,
                    detail=f"No agent found matching '{name}'. Use GET /agents to list available agents.",
                )
            agent_id = agent["id"]

        # Resolve environment
        if req.environment_id:
            env_id = req.environment_id
        else:
            # Use the first available environment
            envs = await agents_bridge.list_environments(limit=1)
            if not envs:
                raise HTTPException(
                    status_code=404,
                    detail="No environments found. Create one in the Anthropic console.",
                )
            env_id = envs[0]["id"]

        # Trigger the run
        result = await agents_bridge.trigger_run(
            agent_id=agent_id,
            environment_id=env_id,
            message=req.message,
        )

        logger.info("Triggered agent '%s' (%s) — session %s", name, agent_id, result["session_id"])
        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to run agent '%s': %s", name, e)
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/{agent_id}")
async def get_agent(agent_id: str):
    """Get full details of a specific agent."""
    try:
        agent = await agents_bridge.get_agent(agent_id)
        return agent
    except Exception as e:
        logger.error("Failed to get agent %s: %s", agent_id, e)
        raise HTTPException(status_code=502, detail=str(e))
