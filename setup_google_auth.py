"""Run this script once to authenticate ATLAS with your Google account.

Usage:
    cd C:\A.T.L.A.S\backend
    python ../setup_google_auth.py

It will open a browser window — sign in with your Google account and grant
ATLAS permission to read Gmail and Calendar. The token is saved at
.credentials/token.json and reused for all future sessions.
"""

import sys
import os

# Add backend to path so we can import config and services
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "backend"))

from services.google_auth import get_credentials

print("Starting Google OAuth flow...")
print("A browser window should open. Sign in and grant permissions.")
print()

try:
    creds = get_credentials()
    print()
    print("Authentication successful!")
    print(f"Token saved. Gmail and Calendar are now connected.")
    print(f"Restart ATLAS to pick up the new credentials.")
except Exception as e:
    print(f"Authentication failed: {e}")
    sys.exit(1)
