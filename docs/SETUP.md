# ATLAS v4 — Windows Setup Guide

Step-by-step first install on Windows 10/11.

---

## Prerequisites

- **Python 3.11+** — [python.org/downloads](https://www.python.org/downloads/)
- **Node.js 20+** — [nodejs.org](https://nodejs.org/)
- **Git** — [git-scm.com](https://git-scm.com/)

Verify:

```powershell
python --version    # 3.11+
node --version      # 20+
git --version
```

---

## 1. Clone the repo

```powershell
git clone https://github.com/Cureodev/atlas.git C:\A.T.L.A.S
cd C:\A.T.L.A.S
```

---

## 2. Python dependencies

```powershell
cd backend
pip install -r requirements.txt
cd ..
```

This installs FastAPI, Anthropic SDK, Kokoro TTS, faster-whisper, openWakeWord, Google API clients, and all other dependencies.

**Note:** First run of faster-whisper will download ~150MB of Whisper model files. Kokoro models (~80MB) download on first TTS call.

---

## 3. Create `.env`

Copy the example and fill in your keys:

```powershell
copy .env.example .env
```

Open `.env` in a text editor and set:

```ini
# REQUIRED — get from console.anthropic.com
ANTHROPIC_API_KEY=sk-ant-api03-your-key-here

# Optional — defaults work fine
ANTHROPIC_MODEL_REASONING=claude-sonnet-5
ANTHROPIC_MODEL_FAST=claude-haiku-4-5-20251001
MONTHLY_BUDGET_WARNING=15.00
```

**Getting your Anthropic API key:**

1. Go to [console.anthropic.com](https://console.anthropic.com)
2. Navigate to API Keys
3. Create a new key
4. Copy the full key (starts with `sk-ant-`)
5. Paste into `.env` — no quotes, no trailing spaces

---

## 4. Google OAuth (Gmail + Calendar)

**Skip this step if you don't need email/calendar integration yet.** ATLAS works fine without it — those features just won't load data.

1. Go to [Google Cloud Console](https://console.cloud.google.com)
2. Create a new project (or use an existing one)
3. Enable **Gmail API** and **Google Calendar API**
4. Go to Credentials → Create OAuth 2.0 Client ID
   - Application type: **Desktop app**
   - Name: ATLAS
5. Download the JSON file
6. Save it to `C:\A.T.L.A.S\google_credentials\credentials.json`

```powershell
mkdir google_credentials
# Copy downloaded JSON here as credentials.json
```

7. Update `.env`:

```ini
GOOGLE_CREDENTIALS_PATH=./google_credentials/credentials.json
```

**First run:** ATLAS will open a browser window for Google sign-in. Authorize the app. The refresh token is cached locally — you won't need to sign in again.

---

## 5. Wake word model (optional)

For "Hey ATLAS" voice activation:

1. Train a custom model at [openwakeword.com/train](https://openwakeword.com/train)
   - Wake word: "Hey ATLAS"
   - Follow the training steps (record samples)
   - Download the `.onnx` model file
2. Place it at `C:\A.T.L.A.S\models\hey_atlas.onnx`

Or disable wake word in `.env`:

```ini
WAKE_WORD_ENABLED=false
```

---

## 6. Node.js dependencies (Electron)

```powershell
cd C:\A.T.L.A.S
npm install
```

If Electron binary fails to download automatically:

```powershell
# Manual download (PowerShell)
$v = "35.7.5"
Invoke-WebRequest -Uri "https://github.com/electron/electron/releases/download/v$v/electron-v$v-win32-x64.zip" -OutFile "$env:TEMP\electron.zip"
Remove-Item -Recurse -Force node_modules\electron\dist -ErrorAction SilentlyContinue
Expand-Archive "$env:TEMP\electron.zip" -DestinationPath "node_modules\electron\dist" -Force
"electron.exe" | Out-File -Encoding ascii -NoNewline "node_modules\electron\path.txt"
```

---

## 7. Launch ATLAS

```powershell
cd C:\A.T.L.A.S
npm start
```

This will:

1. Start the Python backend on `http://127.0.0.1:8787`
2. Open the Electron window with the ATLAS HUD
3. Create a system tray icon
4. Register `Ctrl+Space` global hotkey

---

## Verify it works

- **Health check:** Open `http://127.0.0.1:8787/health` in a browser — should return `{"ok": true}`
- **Chat:** Type a message in ATLAS and press Enter
- **Hotkey:** Switch to another app, press `Ctrl+Space` — ATLAS should appear
- **Tray:** Right-click the tray icon — should show Show/Hide/Quit menu

---

## Troubleshooting

**"Chat error: 500"**
→ Check `ANTHROPIC_API_KEY` in `.env`. Verify the key is valid at [console.anthropic.com](https://console.anthropic.com).

**"Google credentials not found"**
→ Expected if you skipped Step 4. Gmail/Calendar features won't work until OAuth is set up.

**"Wake word model not found"**
→ Expected if you skipped Step 5. Set `WAKE_WORD_ENABLED=false` in `.env` to suppress the warning.

**Electron won't start**
→ Check that `node_modules/electron/dist/electron.exe` exists. If not, follow the manual download in Step 6.

**Port 8787 already in use**
→ Change `BACKEND_PORT=8788` in `.env`.

---

## Vault setup

ATLAS watches `C:\AI Operations Platform\08 - ATLAS\` for vault files. Create these files for full functionality:

- `Priorities.md` — Your task list
- `Personal Preferences.md` — Communication style, timezone, etc.
- `Email Rules.md` — How to handle different email types

Changes in Obsidian or any editor are picked up within seconds.

---

## Cost

- **Anthropic API:** ~$8-15/mo (Sonnet 5 + Haiku 4.5)
- **Everything else:** $0 (Kokoro TTS, faster-whisper STT, openWakeWord — all local)
- Budget warning at $15/mo (configurable in `.env`)
