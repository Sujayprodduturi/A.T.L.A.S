"""ATLAS v4 — Configuration loaded from .env"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root (one level up from backend/)
_project_root = Path(__file__).resolve().parent.parent
load_dotenv(_project_root / ".env")

# ─── Anthropic API ───
ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL_REASONING: str = os.getenv("ANTHROPIC_MODEL_REASONING", "claude-sonnet-5")
ANTHROPIC_MODEL_REVIEWER: str = os.getenv("ANTHROPIC_MODEL_REVIEWER", "claude-opus-5-5")
ANTHROPIC_MODEL_FAST: str = os.getenv("ANTHROPIC_MODEL_FAST", "claude-haiku-4-5-20251001")

# ─── Budget ───
MONTHLY_BUDGET_WARNING: float = float(os.getenv("MONTHLY_BUDGET_WARNING", "15.00"))

# ─── Google OAuth ───
GOOGLE_CREDENTIALS_PATH: str = os.getenv(
    "GOOGLE_CREDENTIALS_PATH",
    str(_project_root / "google_credentials" / "credentials.json"),
)

# ─── Vault ───
VAULT_ROOT: Path = Path(os.getenv("VAULT_ROOT", str(_project_root / "vault")))
ATLAS_BRAIN_DIR: Path = VAULT_ROOT / "08 - ATLAS"
SESSION_HANDOVER: Path = VAULT_ROOT / "00 - Context" / "Session Handover.md"
DECISION_LOG: Path = VAULT_ROOT / "03 - Ideas & Decisions" / "Decision Log.md"

# ─── Backend ───
BACKEND_HOST: str = os.getenv("BACKEND_HOST", "127.0.0.1")
BACKEND_PORT: int = int(os.getenv("BACKEND_PORT", "8787"))

# ─── Voice — TTS ───
TTS_PROVIDER: str = os.getenv("TTS_PROVIDER", "edge")
TTS_VOICE: str = os.getenv("TTS_VOICE", "en-GB-RyanNeural")

# ─── Web Search (Anthropic native server tool) ───
# When enabled, ATLAS can search the web on freeform/news answers. The model
# decides when to search; WEB_SEARCH_MAX_USES caps searches per query (cost).
WEB_SEARCH_ENABLED: bool = os.getenv("WEB_SEARCH_ENABLED", "true").lower() == "true"
WEB_SEARCH_MAX_USES: int = int(os.getenv("WEB_SEARCH_MAX_USES", "5"))

# ─── Voice — Wake Word ───
WAKE_WORD_ENABLED: bool = os.getenv("WAKE_WORD_ENABLED", "true").lower() == "true"
WAKE_WORD_THRESHOLD: float = float(os.getenv("WAKE_WORD_THRESHOLD", "0.5"))
WAKE_WORD_MODEL: Path = Path(os.getenv(
    "WAKE_WORD_MODEL",
    str(_project_root / "models" / "hey_atlas.onnx"),
))

# ─── Paths ───
PROJECT_ROOT: Path = _project_root
BUDGET_DIR: Path = _project_root / ".budget"
CREDENTIALS_DIR: Path = _project_root / ".credentials"
ORCHESTRATOR_DIR: Path = _project_root / ".orchestrator"
ORCHESTRATOR_DB: Path = Path(os.getenv(
    "ORCHESTRATOR_DB",
    str(ORCHESTRATOR_DIR / "jobs.db"),
))

# ─── T3 Code Orchestration ───
T3_CLI_PATH: str = os.getenv(
    "T3_CLI_PATH",
    str(Path.home() / ".t3" / "bin" / "t3.cmd"),
)
T3_DEFAULT_PROVIDER: str = os.getenv("T3_DEFAULT_PROVIDER", "antigravity")
T3_DEFAULT_MODEL: str = os.getenv("T3_DEFAULT_MODEL", "gemini-4-neon")
T3_DEFAULT_THOUGHT_LEVEL: str = os.getenv("T3_DEFAULT_THOUGHT_LEVEL", "medium")
CONTENT_EVALS_DIR: Path = Path(os.getenv(
    "CONTENT_EVALS_DIR",
    r"C:\Content\memory\evals",
))
CONTENT_EVAL_BRIEFS_PATH: Path = Path(os.getenv(
    "CONTENT_EVAL_BRIEFS_PATH",
    str(CONTENT_EVALS_DIR / "latest-briefs.json"),
))
WORKER_OUTPUT_SCHEMA_PATH: Path = Path(os.getenv(
    "WORKER_OUTPUT_SCHEMA_PATH",
    r"C:\Content\plans\worker-output-schema.json",
))

# ─── Telegram Bot (optional phone video review + Approve/Revise buttons) ───
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")
T3_PROJECTS: dict[str, str] = {
    "content": "cfdd13dc-0f69-4958-aaa8-227967cb77d3",
    "atlas": "ca61be65-e868-42bf-be45-cfc5db456593",
    "copilot": "fb8556ff-0aef-418f-804b-c626b4c61e83",
    "agent-stack": "mcp:c9b087c9-b75e-4e98-acca-683a0af7d3b6",
}

# Writable vault paths (POST /vault/write whitelist)
VAULT_WRITABLE_PATHS: list[str] = [
    "08 - ATLAS/Priorities.md",
    "08 - ATLAS/Personal Preferences.md",
    "08 - ATLAS/Email Rules.md",
]
