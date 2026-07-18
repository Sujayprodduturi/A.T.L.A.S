"""ATLAS v4 — Vault API routes.

GET  /vault/priorities   — current Priorities.md
GET  /vault/context      — Context.md (ATLAS brain)
GET  /vault/file?path=   — any vault file by relative path
POST /vault/write        — append/rewrite to whitelisted paths
"""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Literal

from services import vault as vault_service

router = APIRouter(prefix="/vault", tags=["vault"])


class VaultWriteRequest(BaseModel):
    path: str
    content: str
    mode: Literal["append", "rewrite"] = "append"


@router.get("/priorities")
async def get_priorities():
    content = vault_service.read_priorities()
    if content is None:
        raise HTTPException(404, "Priorities.md not found")
    return {"path": "08 - ATLAS/Priorities.md", "content": content}


@router.get("/context")
async def get_context():
    content = vault_service.read_context()
    if content is None:
        raise HTTPException(404, "Context.md not found")
    return {"path": "08 - ATLAS/Context.md", "content": content}


@router.get("/quick-reference")
async def get_quick_reference():
    content = vault_service.read_quick_reference()
    if content is None:
        raise HTTPException(404, "Quick Reference.md not found")
    return {"path": "08 - ATLAS/Quick Reference.md", "content": content}


@router.get("/session-handover")
async def get_session_handover():
    content = vault_service.read_session_handover()
    if content is None:
        raise HTTPException(404, "Session Handover.md not found")
    return {"path": "00 - Context/Session Handover.md", "content": content}


@router.get("/recent")
async def get_recent():
    """Most recently modified ATLAS-brain files — feeds the vault panel."""
    import config
    from datetime import datetime, timezone

    brain = config.ATLAS_BRAIN_DIR
    if not brain.exists():
        return {"files": [], "count": 0, "last_write": None}

    files = []
    for p in brain.glob("*.md"):
        if p.name == "README.md":
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        files.append({"name": p.name, "mtime": mtime})

    files.sort(key=lambda f: -f["mtime"])
    now = datetime.now(timezone.utc).timestamp()

    def ago(ts: float) -> str:
        mins = int((now - ts) / 60)
        if mins < 1:
            return "just now"
        if mins < 60:
            return f"{mins}m ago"
        hours = mins // 60
        if hours < 24:
            return f"{hours}h ago"
        return f"{hours // 24}d ago"

    out = [
        {
            "name": f["name"],
            "ago": ago(f["mtime"]),
            "recent": (now - f["mtime"]) < 3600,  # highlight if edited < 1h
        }
        for f in files[:6]
    ]
    last_write = ago(files[0]["mtime"]) if files else None
    return {"files": out, "count": len(files), "last_write": last_write}


@router.get("/file")
async def get_file(path: str = Query(..., description="Relative path from vault root")):
    content = vault_service.read_file(path)
    if content is None:
        raise HTTPException(404, f"File not found: {path}")
    return {"path": path, "content": content}


@router.post("/write")
async def write_file(req: VaultWriteRequest):
    success = vault_service.write_file(req.path, req.content, req.mode)
    if not success:
        raise HTTPException(
            403,
            f"Write denied — '{req.path}' is not in the writable whitelist or write failed",
        )
    return {"ok": True, "path": req.path, "mode": req.mode}
