# A.T.L.A.S

Personal JARVIS-style AI assistant (Electron + FastAPI on `:8787` + Kokoro TTS + faster-whisper STT + openWakeWord + self-contained `vault/`).

## Standing Rules
- **Vault root:** `C:\A.T.L.A.S\vault` (`VAULT_ROOT` in `.env` and `backend/config.py`). ATLAS brain files live under `vault/08 - ATLAS/`.
- **Branching (`dev` / `main`):** Do all new work on `dev`; keep `main` as the tested stable baseline. Only merge to `main` after verifying in the Electron app.
- **Git changelog:** Commit and push descriptive changes to `origin` after each completed change (do not batch indefinitely).
- **Managed Agents:** ATLAS calls the Anthropic Managed Agents API directly in `backend/services/agents_bridge.py` (`httpx` + `ANTHROPIC_API_KEY`); it does not depend on `managed-agents-mcp` or `C:\AI Operations Platform`.
- **Memory & Revamp Vision:** Read `memory/MEMORY.md` and `memory/atlas-vnext-vision.md` before designing or modifying agent capabilities. Check `.plans/drafts/atlas-true-assistant/plan.md` for the true-assistant revamp draft.
- **Windows backend gotcha:** `uvicorn --reload` can be unreliable on Windows; restart the Python backend cleanly to pick up server changes.
