"""ATLAS v4 — WebSocket push channel for proactive interrupts.

WS /ws — Frontend subscribes for real-time interrupt push.
The scheduler service broadcasts events through the ConnectionManager.
"""

import json
import logging
from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger("atlas.routes.events")

router = APIRouter(tags=["events"])


class ConnectionManager:
    """Manages active WebSocket connections and broadcasts events."""

    def __init__(self):
        self._connections: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self._connections.append(ws)
        logger.info("WebSocket connected (%d total)", len(self._connections))

    def disconnect(self, ws: WebSocket):
        if ws in self._connections:
            self._connections.remove(ws)
        logger.info("WebSocket disconnected (%d remaining)", len(self._connections))

    async def broadcast(self, data: dict):
        """Send data to all connected clients. Silently removes dead connections."""
        dead = []
        for ws in self._connections:
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)

        for ws in dead:
            self.disconnect(ws)

    @property
    def count(self) -> int:
        return len(self._connections)


# Singleton — imported by scheduler and main.py
ws_manager = ConnectionManager()


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    """WebSocket endpoint for proactive interrupt push.

    Frontend connects on load. Server pushes events like:
      {"event": "interrupt", "data": {"type": "email", "title": "...", ...}}
      {"event": "interrupt", "data": {"type": "calendar", "title": "...", ...}}
    """
    await ws_manager.connect(ws)
    try:
        while True:
            # Keep connection alive — also allows client to send commands
            data = await ws.receive_text()
            # Handle client messages if needed (e.g., acknowledge, dismiss)
            try:
                msg = json.loads(data)
                if msg.get("type") == "ping":
                    await ws.send_json({"type": "pong"})
                elif msg.get("type") == "dismiss":
                    # Client dismissed an interrupt — could log or track
                    logger.debug("Interrupt dismissed: %s", msg.get("id", "?"))
            except json.JSONDecodeError:
                pass

    except WebSocketDisconnect:
        ws_manager.disconnect(ws)
