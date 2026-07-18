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
