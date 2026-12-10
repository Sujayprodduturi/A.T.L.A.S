---
name: reference_atlas-repo
description: ATLAS v4 GitHub repo location and key paths
metadata: 
  node_type: memory
  type: reference
  originSessionId: 90c0bbc2-a93c-45e8-b529-6f1c03e74551
---

ATLAS repo: https://github.com/Sujayprodduturi/A.T.L.A.S (public — never commit vault/ or credentials)
Local path: C:\A.T.L.A.S
Stack: Electron + Python FastAPI (port 8787) + Anthropic API (Opus 5.5 QA + Sonnet 5 + Haiku 4.5) + Edge Neural TTS (en-GB-RyanNeural; Kokoro fallback) + faster-whisper STT
Vault: C:\A.T.L.A.S\vault\08 - ATLAS
Google Cloud OAuth (Gmail/Calendar): configured locally via .env / google_credentials/ (never commit)

v5 (Jul 2026): frontend is a 1920x1080 scale-to-fit HUD replicating the "6a" design
(source extracted to scratchpad from user's Downloads/ATLAS Dashboard (standalone).html).
Orb states: STANDBY cyan / LISTENING green / THINKING+SPEAKING amber. New backend:
agent_registry (topology status), intel_scanner (RSS + Haiku ranking, 15-min cycle),
mission.py (MVP day clock from 2026-07-09 + Validation.md + Open Decisions.md),
routes/metrics.py (/topology/live, /metrics/*, /timeline/today, /news/latest).
Gotcha: /agents/{agent_id} catch-all in routes/agents.py — don't add /agents/* endpoints.
Uvicorn --reload watcher unreliable on Windows: kill python processes to pick up backend changes.
Global stop hotkey: Ctrl+Shift+X (Ctrl+Shift+S conflicted). Escape also stops.
