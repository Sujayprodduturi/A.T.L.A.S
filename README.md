# A.T.L.A.S

**Autonomous Tactical Liaison & Advisory System**

Personal AI operations agent — voice-activated, always-on desktop assistant built on Anthropic's Claude (Sonnet 5 + Haiku 4.5), with local TTS (Kokoro-82M), local STT (faster-whisper), and custom wake word detection (openWakeWord). Runs as an Electron app on Windows with a Python FastAPI backend.

---

## Architecture

```
Electron shell (tray icon, global hotkeys, IPC)
    │  spawns python -u main.py → uvicorn on :8787
    ▼
┌─────────────────────────────────────────────────────┐
│ FastAPI Backend (localhost:8787)                     │
│                                                     │
│  Routes:                                            │
│   POST /chat       SSE streaming chat + intent      │
│   GET  /vault/*    Live vault reader + file watcher  │
│   POST /voice/tts  Kokoro TTS → WAV bytes           │
│   POST /voice/stt  faster-whisper → transcript      │
│   GET  /gmail/*    OAuth2 Gmail inbox/send/draft     │
│   GET  /calendar/* OAuth2 Calendar events            │
│   POST /agents/*   Anthropic Managed Agents bridge   │
│   GET  /tasks/*    tasks.md CRUD + scheduled tasks   │
│   GET  /events     SSE push for proactive items      │
│   WS   /ws         WebSocket push channel            │
│   GET  /metrics    Agent registry + cost + vault     │
│                                                     │
│  Services:                                          │
│   llm.py           Tiered routing (Sonnet/Haiku)    │
│   budget.py        Monthly spend tracker + sparkline │
│   tts.py           Kokoro-82M local TTS engine      │
│   stt.py           faster-whisper local STT          │
│   wake.py          openWakeWord "Hey ATLAS" listener │
│   vault.py         Watchdog observer on Obsidian     │
│   intel_scanner.py RSS poller + Haiku ranker         │
│   scheduler.py     Background task scheduler         │
│   dismisser.py     Unified mark-done across surfaces │
│   article_fetcher  URL→text extractor for news       │
│   agent_registry   Live agent topology state         │
│   gmail_client.py  Google Gmail API wrapper          │
│   calendar_client  Google Calendar API wrapper       │
│   tasks_file.py    tasks.md parser + writer          │
│   tasks_bridge.py  Shared task source bridge         │
│   scheduled_tasks  Vault-driven task registry        │
│   mission.py       MVP sprint day counter            │
│   google_auth.py   OAuth2 flow + token management    │
│   agents_bridge.py Managed Agents API client         │
└─────────────────────────────────────────────────────┘
    │  served via NoCacheStatic
    ▼
┌─────────────────────────────────────────────────────┐
│ Frontend (vanilla HTML/CSS/JS — no framework)       │
│                                                     │
│  1920×1080 HUD canvas scaled to any window size     │
│  Three-column layout:                               │
│    LEFT   — Agent Topology (L3→L0) + Knowledge Vault│
│    CENTER — Orb + chat input + day timeline         │
│    RIGHT  — Proactive cards (tasks/email/news/events)│
│  Bottom bar — inbox count, schedule, mission ring,  │
│               validation ring, API cost sparkline,  │
│               decisions counter, system status       │
└─────────────────────────────────────────────────────┘
```

## Stack

| Layer | Tech |
|-------|------|
| Shell | Electron 35+ (tray, global hotkeys, IPC) |
| Frontend | Vanilla HTML/CSS/JS — cinematic HUD, no framework |
| Backend | Python 3.11+ / FastAPI / uvicorn |
| LLM reasoning | Claude Sonnet 5 (freeform, briefs, drafts, event prep) |
| LLM fast | Claude Haiku 4.5 (intent classification, quick acks, lookups) |
| TTS | Kokoro-82M via kokoro-onnx — local, $0, 54 voices |
| STT | faster-whisper — local, $0 |
| Wake word | openWakeWord — custom "Hey ATLAS" ONNX model, local, $0 |
| Email/Calendar | Google API (OAuth2) |
| Vault | watchdog file observer on Obsidian vault |

---

## Features & Implementation Log

Every feature below is live in the codebase. Each entry is a one-liner that tells you what it does, where the code lives, and how it works.

### Core Chat Pipeline

- **Intent classification** — Every user message hits a Step 0 keyword matcher (deterministic, zero-cost) then falls back to Haiku 4.5 for probabilistic classification across 18 intents. Routes to the correct handler before the LLM generates a response. (`backend/routes/chat.py` lines 133–195, `backend/services/llm.py:classify_intent`)
- **SSE streaming with overlapped TTS** — Chat responses stream via Server-Sent Events; completed sentences are queued for TTS playback concurrently while the LLM is still generating, cutting perceived latency by ~60%. (`backend/routes/chat.py:generate`, `frontend/app.js:sendChat + enqueueSentences + playbackLoop`)
- **Tiered model routing** — A `_MODEL_MAP` routes each task type to the right model: Sonnet 5 for reasoning/drafts/briefs, Haiku 4.5 for classification/lookups/quick-acks. No hardcoded replies — every response is model-generated. (`backend/services/llm.py:_MODEL_MAP`)
- **Prompt caching** — System prompts use Anthropic's prompt caching (list-form system messages with `cache_control` blocks) so repeated vault context is billed at 10% of the base input rate. (`backend/routes/chat.py:_build_system_prompt`)
- **Session state injection** — Completed actions (task added, mark done, sleep mode, article fetched) are injected into the system prompt as structured blocks so the LLM knows what just happened and responds accordingly. (`backend/routes/chat.py` lines 370–455)

### Voice

- **Local TTS (Kokoro-82M)** — Text-to-speech runs entirely on-device via kokoro-onnx. British male voice (`bm_george`). Returns 24kHz mono WAV. Provider-abstracted so ElevenLabs can be swapped in via `.env`. (`backend/services/tts.py`, `backend/routes/voice.py`)
- **Local STT (faster-whisper)** — Speech-to-text runs locally. Receives audio from the frontend mic, transcribes, returns text. No cloud STT cost. (`backend/services/stt.py`, `backend/routes/voice.py`)
- **Wake word detection** — Custom "Hey ATLAS" ONNX model trained via openwakeword.com/train. Runs in a background thread from backend boot. On detection, broadcasts a WebSocket event that brings the Electron window to foreground and activates listening mode. (`backend/services/wake.py`, `models/hey_atlas.onnx`, `electron/main.js:atlas:focus-request`)
- **TTS audio quality fix** — Fixed distortion caused by sample-rate mismatch and buffer alignment. Reduced first-speech latency by ~60% by pre-loading the Kokoro model at startup instead of lazily on first request.
- **Voice overlap streaming** — TTS playback starts as soon as the first complete sentence arrives from the LLM stream, rather than waiting for the full response. Sentences queue and play back sequentially while new ones are still being generated. (`frontend/app.js:enqueueSentences + playbackLoop`)

### Email & Calendar

- **Gmail integration** — OAuth2 Google API. Surfaces unread emails, shows full email body in drill-down, drafts replies, sends on confirmation. (`backend/services/gmail_client.py`, `backend/routes/gmail.py`)
- **Email filtering** — Only fetches Primary category + LinkedIn emails from the last 3 days, cutting noise from promotions/social/updates. (`backend/routes/gmail.py`)
- **Calendar integration** — OAuth2 Google API. Shows today's events, next 7 days, event drill-down with AI-generated prep notes. (`backend/services/calendar_client.py`, `backend/routes/calendar.py`)
- **LLM awareness of loaded data** — When emails or calendar events are loaded in the UI, they're injected into the chat system prompt so the LLM can answer questions like "what's on my calendar today" or "summarize that email from X" without a separate API call.

### Tasks

- **Shared tasks.md** — Tasks live in `00 - Context/tasks.md` in the Obsidian vault. Every Claude session (ATLAS, Cowork, etc.) reads and writes the same file. Three priority tiers: HIGH, MEDIUM, LOW. (`backend/services/tasks_file.py`, `backend/routes/tasks_file.py`)
- **Add task via chat** — Say "add a task for X" and Haiku extracts title, description, and priority, then writes to tasks.md. A WebSocket event syncs the right-column card list immediately. (`backend/routes/chat.py` Step 1c task_add handler)
- **Mark done via chat** — Say "done with X" / "finished the Y" / "mark Z done" and a unified dismisser fuzzy-matches across tasks, emails, and events using Haiku, then executes the right action (delete task line, mark email read, dismiss event from UI). (`backend/services/dismisser.py`)
- **Mark-done sync** — When a task is dismissed from the chat or the UI, both surfaces update: the tasks.md file is modified, the right-column card fades out, and a WebSocket event notifies any other open session. (`backend/services/dismisser.py`, `frontend/app.js`)
- **Auto-fade dismissed items** — After marking an item done, the card in the right column fades out with a 1-minute delay animation instead of disappearing instantly, giving the user time to undo.
- **+Add task modal** — The `+` button in the right column opens an in-app modal (not `window.prompt`, which Electron blocks) with title, description, and priority picker. (`frontend/index.html:task-modal`, `frontend/app.js:addTask/saveTaskModal`)

### Scheduled Tasks

- **Vault-driven task registry** — Scheduled tasks (morning brief, weekly council review, event scan, etc.) are defined in `08 - ATLAS/Scheduled Tasks.md` in the vault. Adding a new task is a vault edit — no code change needed. Each task has aliases, an output-path pattern with `{date}`, and a description. (`backend/services/scheduled_tasks.py`)
- **Query by voice** — Say "what's my morning brief" or "run the event scan" and ATLAS fuzzy-matches the phrase to a registered task via Haiku, finds today's output file by glob, and reads it back. If it hasn't run yet, says so honestly. (`backend/services/scheduled_tasks.py:match_task + get_today`)

### Intel & News

- **RSS poller + Haiku ranker** — Every 15 minutes, polls tech/startup RSS feeds, extracts competitor names from the vault's Competitive Landscape file, ranks headlines for relevance using Haiku, writes findings to `08 - ATLAS/Intel Feed.md`, and surfaces high-relevance items as news cards via WebSocket. (`backend/services/intel_scanner.py`)
- **Article body fetcher** — When summarizing a news item, fetches the full article HTML, extracts body text via a stdlib HTML parser (no extra deps), and sends up to 6000 chars to Sonnet for summarization. Fails gracefully on paywalls/JS-only sites. (`backend/services/article_fetcher.py`)
- **News categorization** — News items are grouped by category (competitor intel vs. industry news) in the right-column card list for easier scanning.

### Vault & Knowledge

- **Live vault watcher** — A watchdog file observer monitors the Obsidian vault directory. On any file change, the in-memory vault context refreshes automatically. ATLAS always reads fresh files, never stale snapshots. (`backend/services/vault.py`)
- **Vault file reader** — The `/vault/read` endpoint returns file contents from the vault. The system prompt loader reads priorities, founder context, weekly plans, competitive landscape, discovery sprint data, event scans, personal preferences, and email rules. (`backend/routes/vault.py`)
- **Vault write whitelist** — Only specific files can be written via the API (`08 - ATLAS/Priorities.md`, `Personal Preferences.md`, `Email Rules.md`), preventing accidental corruption of the broader vault. (`backend/config.py:VAULT_WRITABLE_PATHS`)

### Agent Topology & Registry

- **Live agent registry** — Each backend service (mail, calendar, intel, triage, brief, core, vox, dispatch, library) reports its state (online/thinking/error), a one-line status, and key-value stats to a central registry. The frontend polls `/metrics` and renders a 4-tier topology map (L3 Sensors → L2 Cognition → L1 Core → L0 Actuators) with live status on each node. (`backend/services/agent_registry.py`, `frontend/app.js:updateTopology`)
- **Node drill-down** — Click any topology node to open a drill-down overlay in the center stage showing the agent's full status, recent activity, and relevant data (e.g., clicking Mail shows recent emails, clicking Calendar shows upcoming events with AI prep notes). (`frontend/app.js:showDrillDown`)
- **Managed Agents bridge** — Trigger Anthropic Managed Agents (external agents with their own sandbox) directly from the HUD via the `/agents` route. (`backend/services/agents_bridge.py`, `backend/routes/agents.py`)

### Sleep Mode

- **Sleep mode** — Say "done for the day", "sleep time", "day off", or any of 20+ farewell phrases. ATLAS gives a warm 1–2 sentence goodbye (model-generated, never mentions the UI), then the HUD dims to `opacity: 0.08` with only the orb core staying bright. Deterministic keyword matching (Step 0) bypasses Haiku entirely for reliability. (`backend/routes/chat.py` Step 0 + Step 1c½, `frontend/style.css:.sleep-mode`, `frontend/app.js:enterSleepMode/exitSleepMode`)
- **Wake from sleep** — Click the orb or send any chat message to exit sleep mode. The HUD fades back in with a 0.6s transition. (`frontend/app.js:exitSleepMode`)
- **Dim after response** — The HUD dims only after ATLAS finishes speaking (after TTS playback completes), not mid-response. The sleep_mode SSE event sets a flag, and `enterSleepMode()` runs after `await playbackPromise`. (`frontend/app.js:sendChat` completion block)

### Budget & Cost

- **Monthly spend tracker** — Tracks cumulative input/output tokens per model per calendar month, plus per-day aggregates for the last 14 days. Persists to `.budget/current_month.json`. Warning at configurable threshold ($15/mo default). (`backend/services/budget.py`)
- **Cache-aware billing** — Cache reads are metered at 10% of base input rate, cache writes at 125%. The sparkline and cost display in the bottom bar reflect accurate costs. (`backend/services/budget.py:_PRICING`)
- **7-day cost sparkline** — The bottom bar shows a 7-day SVG sparkline of daily API spend with the current total and a trend indicator. (`frontend/app.js:renderCostSparkline`)

### Frontend HUD

- **1920x1080 scaled canvas** — The HUD is designed at 1920x1080 and scaled via CSS `transform: scale()` to fit any window size, maintaining pixel-perfect layout. (`frontend/style.css`, `frontend/app.js:handleResize`)
- **Three-column layout** — Left: Agent Topology + Knowledge Vault. Center: Orb + chat input + day timeline. Right: Proactive cards (tasks, email, news, events) with tab filtering. (`frontend/index.html`)
- **Orb state machine** — The central orb animates through states: standby → listening → thinking → speaking → standby. Each state has a distinct color, tag text, and quote. Sleep mode adds a "SLEEPING" state with enhanced cyan glow. (`frontend/app.js:ORB_STATES + setOrbState`)
- **Day timeline** — A horizontal strip showing the current day's events and tasks plotted against a 06:00–24:00 time axis with a "NOW" marker. (`frontend/app.js:renderTimeline`)
- **Bottom bar metrics** — Inbox unread count, today's schedule count, mission MVP progress ring, validation progress ring, API cost sparkline, open decisions counter, system status indicator. (`frontend/index.html:.botbar`, `frontend/app.js:updateBottomBar`)
- **Proactive cards** — Right column shows actionable items (tasks, unread emails, news, upcoming events) as cards. Each card is clickable for drill-down. Tab bar filters by type. Badge counts update in real-time via WebSocket. (`frontend/app.js:renderCards + switchTab`)
- **WebSocket push** — A persistent WebSocket connection pushes real-time updates: new emails, upcoming events, task changes, wake word triggers, agent status changes, and sleep mode signals. (`backend/routes/events.py:ws_manager`, `frontend/app.js:connectWS`)
- **STOP button + hotkey** — Ctrl+Shift+X global hotkey or the STOP button interrupts TTS playback and aborts the current SSE stream mid-response. Escape key also stops. (`electron/hotkey.js`, `frontend/app.js:stopSpeaking`)
- **Mute toggle** — MUTE button disables TTS playback. Chat still works text-only. The orb skips the speaking state when muted. (`frontend/app.js:toggleMute`)
- **Mode switcher** — OPS / FOCUS / EVENING modes change the greeting and context emphasis. (`frontend/app.js:setMode`)
- **No-cache static serving** — Backend serves frontend files with `Cache-Control: no-cache, must-revalidate` via a custom `NoCacheStatic` class, preventing stale CSS/JS after restarts. (`backend/main.py:NoCacheStatic`)

### Electron Shell

- **Backend lifecycle** — Electron spawns `python -u main.py` as a child process, polls `/health` until the backend responds, then opens the BrowserWindow at `http://localhost:8787`. On quit, `taskkill /f /t` ensures the entire Python process tree dies. (`electron/main.js`)
- **System tray** — Minimizes to tray instead of closing. Tray icon with context menu for show/quit. (`electron/tray.js`)
- **Global hotkey** — Ctrl+Space toggles the ATLAS window from any app. Ctrl+Shift+X stops speech globally. (`electron/hotkey.js`)
- **Wake word IPC** — When the wake word is detected, the renderer calls `atlas.requestFocus()` via the context bridge. The main process brings the window to foreground. (`electron/main.js:atlas:focus-request`, `electron/preload.js`)

---

## Setup

See [docs/SETUP.md](docs/SETUP.md) for full installation instructions.

### Quick start

```powershell
# 1. Clone
git clone https://github.com/Sujayprodduturi/A.T.L.A.S.git C:\A.T.L.A.S
cd C:\A.T.L.A.S

# 2. Configure
copy .env.example .env
# Edit .env — set ANTHROPIC_API_KEY, VAULT_ROOT, etc.

# 3. Python deps
cd backend && pip install -r requirements.txt && cd ..

# 4. Google OAuth (for Gmail + Calendar)
python setup_google_auth.py

# 5. Node deps
npm install

# 6. Launch
npm start
```

### Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `ANTHROPIC_API_KEY` | (required) | Anthropic API key |
| `ANTHROPIC_MODEL_REASONING` | `claude-sonnet-5` | Model for freeform chat, briefs, drafts |
| `ANTHROPIC_MODEL_FAST` | `claude-haiku-4-5-20251001` | Model for intent classification, quick acks |
| `MONTHLY_BUDGET_WARNING` | `15.00` | Monthly spend warning threshold ($) |
| `VAULT_ROOT` | `C:\AI Operations Platform` | Path to Obsidian vault |
| `TTS_PROVIDER` | `kokoro` | TTS engine (`kokoro` or `elevenlabs`) |
| `TTS_VOICE` | `bm_george` | Kokoro voice ID |
| `WAKE_WORD_ENABLED` | `true` | Enable/disable "Hey ATLAS" |
| `WAKE_WORD_THRESHOLD` | `0.5` | Wake word detection confidence threshold |
| `BACKEND_HOST` | `127.0.0.1` | Backend bind address |
| `BACKEND_PORT` | `8787` | Backend port |

## Cost

~$8–15/mo on Anthropic API (intro usage). All voice processing (TTS, STT, wake word) runs locally at $0. Budget warning at configurable threshold.

## Keyboard shortcuts

| Shortcut | Action |
|----------|--------|
| `Ctrl+Space` | Toggle ATLAS window from any app |
| `Ctrl+Shift+X` | Stop speech (global) |
| `Escape` | Stop speech (in HUD) |
| `Enter` | Send chat message |

## Repo structure

```
C:\A.T.L.A.S\
├── backend/
│   ├── main.py                # FastAPI entry + lifespan hooks
│   ├── config.py              # .env loader, all config in one place
│   ├── routes/
│   │   ├── chat.py            # SSE streaming chat + intent pipeline
│   │   ├── voice.py           # TTS + STT endpoints
│   │   ├── gmail.py           # Gmail inbox/send/draft
│   │   ├── calendar.py        # Calendar events
│   │   ├── vault.py           # Vault read/write
│   │   ├── agents.py          # Managed Agents bridge
│   │   ├── tasks.py           # Scheduled task runner
│   │   ├── tasks_file.py      # tasks.md CRUD API
│   │   ├── events.py          # WebSocket manager + SSE push
│   │   └── metrics.py         # Agent registry + cost + vault stats
│   ├── services/
│   │   ├── llm.py             # Tiered model routing (Sonnet/Haiku)
│   │   ├── budget.py          # Monthly spend tracker + sparkline
│   │   ├── tts.py             # Kokoro-82M local TTS
│   │   ├── stt.py             # faster-whisper local STT
│   │   ├── wake.py            # openWakeWord listener thread
│   │   ├── vault.py           # Watchdog file observer
│   │   ├── intel_scanner.py   # RSS poller + Haiku ranker
│   │   ├── scheduler.py       # Background task scheduler
│   │   ├── dismisser.py       # Unified mark-done across surfaces
│   │   ├── article_fetcher.py # URL → text extractor for news
│   │   ├── agent_registry.py  # Live agent topology state
│   │   ├── gmail_client.py    # Google Gmail API wrapper
│   │   ├── calendar_client.py # Google Calendar API wrapper
│   │   ├── tasks_file.py      # tasks.md parser + writer
│   │   ├── tasks_bridge.py    # Shared task source bridge
│   │   ├── scheduled_tasks.py # Vault-driven task registry
│   │   ├── mission.py         # MVP sprint day counter
│   │   ├── google_auth.py     # OAuth2 flow + token refresh
│   │   └── agents_bridge.py   # Managed Agents API client
│   └── prompts/
│       ├── system_freeform.md # Main system prompt template
│       └── system_intent_router.md
├── frontend/
│   ├── index.html             # HUD markup (1920×1080 canvas)
│   ├── style.css              # Cinematic design + sleep mode
│   └── app.js                 # Client logic (~1800 lines)
├── electron/
│   ├── main.js                # Electron main process + backend spawn
│   ├── tray.js                # System tray integration
│   ├── hotkey.js              # Global Ctrl+Space / Ctrl+Shift+X
│   └── preload.js             # Context bridge (atlas.requestFocus)
├── models/
│   └── hey_atlas.onnx         # Custom wake word model
├── docs/
│   └── SETUP.md               # Full installation guide
├── .env.example               # Config template
├── .budget/                   # Persisted monthly spend data
├── .credentials/              # Google OAuth tokens
└── package.json               # Electron 35 + electron-builder
```

---

*Built by Sujay Prodduturi · Powered by Anthropic Claude*
