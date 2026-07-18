# ATLAS v4 — Troubleshooting Prompt for Claude Code

Copy-paste this entire block into Claude Code:

---

## Context

ATLAS v4 is a standalone Electron + Python FastAPI desktop app at `C:\A.T.L.A.S`. It's my personal AI assistant (like JARVIS). The app launches via `npm start` which:

1. Starts Electron (`electron/main.js`)
2. Electron spawns the Python backend (`python main.py` in `backend/`)
3. Backend serves FastAPI on `http://127.0.0.1:8787`
4. Backend also serves the frontend as static files at `/` (from `frontend/`)
5. Electron opens a BrowserWindow loading `http://127.0.0.1:8787`

## Current Problem

The app launches and the UI renders correctly (cinematic HUD design). But when I type a message and press Enter, I get "Connection error: Chat error: 500". The Anthropic API returns 401 (invalid x-api-key).

## What I need you to do

1. **Check if `.env` exists** at `C:\A.T.L.A.S\.env` and verify `ANTHROPIC_API_KEY` is set (don't print the full key — just confirm format `sk-ant-...` and that there's no trailing whitespace, quotes, or newline issues).

2. **Test the API key directly** — run a minimal Python script that imports anthropic, reads the key from `C:\A.T.L.A.S\.env`, and makes a test call to `claude-haiku-4-5-20251001`. Print success or the exact error.

3. **Check if `config.py` is loading `.env` correctly** — the file is at `C:\A.T.L.A.S\backend\config.py`. It uses `python-dotenv` and loads from `Path(__file__).resolve().parent.parent / ".env"`. Verify this resolves to the right path.

4. **Test the backend directly** — cd into `C:\A.T.L.A.S\backend`, run `python -c "from config import ANTHROPIC_API_KEY; print(f'Key starts with: {ANTHROPIC_API_KEY[:20]}...')"` to verify the key is being loaded.

5. **Test the chat endpoint** — with the backend running on port 8787, do:
   ```
   curl -X POST http://127.0.0.1:8787/chat -H "Content-Type: application/json" -d "{\"message\": \"hello\"}"
   ```
   And report what comes back.

6. **If the API key is the issue**, help me generate a new one or fix the `.env` format.

7. **If the API key works but chat still fails**, check the backend logs for the actual traceback.

## Key files

- `C:\A.T.L.A.S\.env` — environment config (API key lives here)
- `C:\A.T.L.A.S\.env.example` — template showing all config vars
- `C:\A.T.L.A.S\backend\config.py` — loads .env, exports all config constants
- `C:\A.T.L.A.S\backend\services\llm.py` — Anthropic client, model routing
- `C:\A.T.L.A.S\backend\routes\chat.py` — POST /chat endpoint with SSE streaming
- `C:\A.T.L.A.S\backend\main.py` — FastAPI app entry point
- `C:\A.T.L.A.S\package.json` — Electron config, `npm start` entry

## Tech stack

- Python 3.12, FastAPI, anthropic SDK, python-dotenv
- Electron 35.x (Node.js v24)
- Models: claude-sonnet-5 (reasoning), claude-haiku-4-5-20251001 (intent classification)
- Port: 8787

## Do NOT

- Modify any frontend files (CSS/HTML/JS) — the UI is working fine
- Change the architecture or add new features
- Touch files unrelated to this specific bug
