"""ATLAS v4 — FastAPI backend entry point"""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path

import logging

from config import BACKEND_HOST, BACKEND_PORT, PROJECT_ROOT
from services.vault import start_watcher, stop_watcher
from routes.vault import router as vault_router
from routes.chat import router as chat_router
from routes.voice import router as voice_router
from routes.gmail import router as gmail_router
from routes.calendar import router as calendar_router
from routes.agents import router as agents_router
from routes.tasks import router as tasks_router
from routes.tasks_file import router as tasks_file_router
from routes.events import router as events_router, ws_manager
from routes.metrics import router as metrics_router
from routes.orchestrator import router as orchestrator_router
from services import scheduler
from services import intel_scanner
from services import orchestrator
from services import telegram_bridge
from services import wake
from services.agent_registry import registry as agent_registry

import asyncio as _asyncio

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown hooks."""
    # ── Startup ──
    start_watcher()

    # Pre-warm TTS in the background so the first spoken reply isn't cold
    # (Kokoro's ONNX model load is otherwise paid on the first synth).
    async def _warm_tts():
        try:
            from services.tts import get_provider
            warm = getattr(get_provider(), "warm", None)
            if warm:
                await _asyncio.to_thread(warm)
        except Exception as e:
            logging.getLogger("atlas.tts").warning("TTS warm-up failed: %s", e)
    _asyncio.create_task(_warm_tts())

    agent_registry.attach_ws(ws_manager)
    intel_scanner.attach_ws(ws_manager)
    orchestrator.init_db()
    orchestrator.attach_ws(ws_manager)
    await telegram_bridge.start_polling()
    await scheduler.start(ws_manager)

    # Wake word listener — bridges "Hey ATLAS" detection to a WebSocket
    # broadcast the renderer picks up. Uses run_coroutine_threadsafe so the
    # openWakeWord callback (running on a sounddevice thread) can safely
    # schedule work on the main event loop.
    main_loop = _asyncio.get_running_loop()

    def _on_wake():
        async def _broadcast():
            await ws_manager.broadcast({
                "event": "wake_word",
                "data": {"phrase": "hey atlas"},
            })
            agent_registry.update("vox", line="Wake word triggered")
        try:
            _asyncio.run_coroutine_threadsafe(_broadcast(), main_loop)
        except Exception as e:
            logging.getLogger("atlas.wake").warning("wake dispatch failed: %s", e)

    wake.start_listener(on_wake=_on_wake)

    yield
    # ── Shutdown ──
    wake.stop_listener()
    await scheduler.stop()
    await telegram_bridge.stop_polling()
    await orchestrator.shutdown()
    stop_watcher()


app = FastAPI(
    title="ATLAS",
    description="Autonomous Tactical Liaison & Advisory System — Backend API",
    version="4.0.0-dev",
    lifespan=lifespan,
)

# ─── CORS (needed for Electron file:// origin) ───
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Register routers ───
app.include_router(vault_router)
app.include_router(chat_router)
app.include_router(voice_router)
app.include_router(gmail_router)
app.include_router(calendar_router)
app.include_router(agents_router)
app.include_router(tasks_router)
app.include_router(tasks_file_router)
app.include_router(events_router)
app.include_router(metrics_router)
app.include_router(orchestrator_router)


# ─── Health check ───
@app.get("/health")
async def health():
    return {"ok": True, "version": "v4.0.0-dev"}


# ─── Serve frontend static files (must be LAST — catches all paths) ───
# NoCacheStatic: send `Cache-Control: no-cache` so browser always revalidates —
# avoids stale CSS/JS after backend restarts during development.
from starlette.responses import Response as _Resp

class NoCacheStatic(StaticFiles):
    def file_response(self, *args, **kwargs) -> _Resp:  # type: ignore[override]
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        return resp

_frontend_dir = PROJECT_ROOT / "frontend"
if _frontend_dir.exists():
    app.mount("/", NoCacheStatic(directory=str(_frontend_dir), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=BACKEND_HOST,
        port=BACKEND_PORT,
        # Electron launches this file directly.  Uvicorn's Windows reloader
        # starts a multiprocessing child, which can fail before the backend
        # binds the port and leaves Electron waiting forever on /health.
        reload=False,
    )
