"""ATLAS v4 — Google OAuth2 authentication.

Handles the OAuth flow for Gmail + Calendar access.
Token cached at .credentials/token.json. First run opens browser for consent.
"""

import logging
from pathlib import Path
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

import config

logger = logging.getLogger("atlas.google_auth")

# Scopes needed for Gmail + Calendar
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.readonly",
]

_TOKEN_PATH = config.CREDENTIALS_DIR / "token.json"
_credentials: Optional[Credentials] = None


def get_credentials() -> Credentials:
    """Return valid Google OAuth credentials. Runs browser flow on first use."""
    global _credentials

    if _credentials and _credentials.valid:
        return _credentials

    # Try loading cached token
    if _TOKEN_PATH.exists():
        _credentials = Credentials.from_authorized_user_file(str(_TOKEN_PATH), SCOPES)

    # Refresh if expired
    if _credentials and _credentials.expired and _credentials.refresh_token:
        try:
            _credentials.refresh(Request())
            _save_token(_credentials)
            logger.info("Google token refreshed")
            return _credentials
        except Exception as e:
            logger.warning("Token refresh failed, will re-auth: %s", e)
            _credentials = None

    # Need fresh auth
    if not _credentials or not _credentials.valid:
        creds_path = Path(config.GOOGLE_CREDENTIALS_PATH)
        if not creds_path.exists():
            raise FileNotFoundError(
                f"Google credentials not found at {creds_path}. "
                "Download OAuth client JSON from Google Cloud Console."
            )

        flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
        _credentials = flow.run_local_server(port=0)
        _save_token(_credentials)
        logger.info("Google OAuth completed — token cached")

    return _credentials


def _save_token(creds: Credentials):
    """Persist token to disk."""
    config.CREDENTIALS_DIR.mkdir(parents=True, exist_ok=True)
    _TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")


def is_authenticated() -> bool:
    """Check if we have valid credentials without triggering auth flow."""
    if _TOKEN_PATH.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(_TOKEN_PATH), SCOPES)
            if creds.valid:
                return True
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                return True
        except Exception:
            pass
    return False
