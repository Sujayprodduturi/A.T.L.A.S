# A.T.L.A.S

**Autonomous Tactical Liaison & Advisory System**

Personal AI operations agent — voice-activated, always-on desktop assistant built on Anthropic's Claude (Sonnet 5 + Haiku 4.5), with local TTS (Kokoro), local STT (faster-whisper), and custom wake word detection (openWakeWord).

<!-- TODO: Add screenshot of the HUD here -->

## What it does

- **Chat** — Ask anything. Routes through Sonnet 5 for reasoning, Haiku 4.5 for fast classification. No hardcoded replies — every response is model-generated.
- **Voice** — "Hey ATLAS" wake word or `Ctrl+Space` push-to-talk. British male voice (Kokoro TTS). All voice processing runs locally ($0).
- **Gmail** — Surfaces unread emails, drafts replies, sends on confirmation. Google OAuth.
- **Calendar** — Today's events and next 7 days. Event drill-down with AI-generated prep notes.
- **Vault sync** — Watches your Obsidian vault in real-time. Ask about priorities, decisions, or context — ATLAS reads fresh files, never stale snapshots.
- **Managed Agents** — Trigger Anthropic Managed Agents (intel scanner, news, etc.) directly from the HUD.
- **Scheduled tasks** — Morning brief, evening digest, inbox triage, news scan — all model-generated from your vault context.
- **Proactive interrupts** — Background scheduler pushes new emails and upcoming calendar events via WebSocket.
- **Budget tracking** — Tracks monthly API spend per model. Warning at configurable threshold.

## Architecture

```
Electron (tray + hotkey + window)
    │
    ▼
Frontend (cinematic HUD — vanilla HTML/CSS/JS)
    │  fetch() + WebSocket
    ▼
FastAPI Backend (localhost:8787)
    ├── /chat         — SSE streaming (Sonnet 5 / Haiku 4.5)
    ├── /vault/*      — Live file watcher + read/write
    ├── /voice/*      — Kokoro TTS + faster-whisper STT
    ├── /gmail/*      — Google API
    ├── /calendar/*   — Google API
    ├── /agents/*     — Anthropic Managed Agents API
    ├── /task/*       — Scheduled task runner
    └── /ws           — WebSocket push channel
```

## Stack

| Layer | Tech |
|-------|------|
| Shell | Electron 35+ |
| Frontend | Vanilla HTML/CSS/JS (cinematic 3a HUD) |
| Backend | Python 3.11+ FastAPI + uvicorn |
| LLM | Anthropic API — Sonnet 5 + Haiku 4.5 |
| TTS | Kokoro-82M via kokoro-onnx (local, $0) |
| STT | faster-whisper (local, $0) |
| Wake word | openWakeWord — custom "Hey ATLAS" ONNX model (local, $0) |
| Email/Cal | Google API (OAuth2) |
| Vault | watchdog file observer on Obsidian vault |

## Setup

See [docs/SETUP.md](docs/SETUP.md) for full installation instructions.

### Quick start

```powershell
# 1. Clone
git clone https://github.com/Cureodev/atlas.git C:\A.T.L.A.S
cd C:\A.T.L.A.S

# 2. Configure
copy .env.example .env
# Edit .env — set ANTHROPIC_API_KEY

# 3. Python deps
cd backend && pip install -r requirements.txt && cd ..

# 4. Node deps
npm install

# 5. Launch
npm start
```

## Cost

~$8-15/mo (Anthropic API, intro pricing). All voice processing is local and free. Budget warning at $15/mo (configurable).

## Keyboard shortcuts

| Shortcut | Action |
|----------|--------|
| `Ctrl+Space` | Toggle ATLAS window from any app |
| `Ctrl+K` | Command palette |
| `Ctrl+Space` (in HUD) | Push-to-talk voice input |

## Repo structure

```
C:\A.T.L.A.S\
├── backend/
│   ├── main.py              # FastAPI entry
│   ├── config.py            # .env loader
│   ├── routes/              # API endpoints
│   ├── services/            # Business logic
│   └── prompts/             # System prompt templates
├── frontend/
│   ├── index.html           # HUD markup
│   ├── style.css            # Cinematic 3a design
│   └── app.js               # Client-side logic
├── electron/
│   ├── main.js              # Electron main process
│   ├── tray.js              # System tray
│   ├── hotkey.js            # Global Ctrl+Space
│   └── preload.js           # Context bridge
├── models/                  # Wake word ONNX model
├── docs/                    # Setup guide
├── .env.example             # Config template
└── package.json             # Electron + build config
```

---

*Part of [Cureo](https://cureo.dev) — Knowledge infrastructure for AI agents.*
