# A.T.L.A.S

**Autonomous Tactical Liaison & Advisory System**

Personal AI operations agent — voice-activated, always-on desktop assistant built on Anthropic's Claude (Sonnet 5 + Haiku 4.5), with local TTS (Kokoro), local STT (faster-whisper), and custom wake word detection (openWakeWord).

## Stack

- **Backend:** Python FastAPI on `localhost:8787`
- **Frontend:** Cinematic HUD (vanilla HTML/CSS/JS)
- **Shell:** Electron (system tray, global hotkey `Ctrl+Space`)
- **LLM:** Anthropic API — Sonnet 5 (reasoning) + Haiku 4.5 (intent classification)
- **TTS:** Kokoro-82M via kokoro-onnx (local, free)
- **STT:** faster-whisper (local, free)
- **Wake Word:** openWakeWord — "Hey ATLAS" (local, free)

## Setup

See [docs/SETUP.md](docs/SETUP.md) for full installation instructions.

## Quick Start

```powershell
# 1. Copy .env.example to .env and fill in your keys
cp .env.example .env

# 2. Install Python dependencies
cd backend && pip install -r requirements.txt

# 3. Install Electron dependencies
cd ../electron && npm install

# 4. Run
npm start
```

## Cost

~$8-15/mo (Anthropic API). All voice processing is local and free.

---

*Part of [Cureo](https://cureo.dev) — Knowledge infrastructure for AI agents.*
