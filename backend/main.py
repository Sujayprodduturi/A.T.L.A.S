"""ATLAS v4 — FastAPI backend entry point"""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from config import BACKEND_HOST, BACKEND_PORT, PROJECT_ROOT


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown hooks."""
    # ── Startup ──
    # Future: start vault watcher, wake word listener, scheduler
    yield
    # ── Shutdown ──
    # Future: stop background services


app = FastAPI(
    title="ATLAS",
    description="Autonomous Tactical Liaison & Advisory System — Backend API",
    version="4.0.0-dev",
    lifespan=lifespan,
)


# ─── Health check ───
@app.get("/health")
async def health():
    return {"ok": True, "version": "v4.0.0-dev"}


# ─── Serve frontend static files ───
_frontend_dir = PROJECT_ROOT / "frontend"
if _frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(_frontend_dir), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=BACKEND_HOST,
        port=BACKEND_PORT,
        reload=True,
    )
