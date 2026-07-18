"""ATLAS v4 — Vault file watcher + in-memory cache.

Watches the ATLAS brain directory and key vault files for changes.
On any file change, invalidates the cached content so the next read is fresh.
"""

import asyncio
import logging
import threading
from pathlib import Path
from typing import Optional

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler, FileModifiedEvent, FileCreatedEvent

import config

logger = logging.getLogger("atlas.vault")


class _VaultChangeHandler(FileSystemEventHandler):
    """Invalidates cache entries when watched files change."""

    def __init__(self, cache: "_VaultCache"):
        self._cache = cache

    def on_modified(self, event):
        if not event.is_directory:
            self._cache.invalidate(Path(event.src_path))

    def on_created(self, event):
        if not event.is_directory:
            self._cache.invalidate(Path(event.src_path))


class _VaultCache:
    """Thread-safe in-memory cache for vault file contents."""

    def __init__(self):
        self._data: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, path: Path) -> Optional[str]:
        key = str(path.resolve())
        with self._lock:
            if key in self._data:
                return self._data[key]

        # Cache miss — read from disk
        try:
            content = path.read_text(encoding="utf-8")
            with self._lock:
                self._data[key] = content
            return content
        except FileNotFoundError:
            logger.warning("Vault file not found: %s", path)
            return None
        except Exception as e:
            logger.error("Error reading vault file %s: %s", path, e)
            return None

    def invalidate(self, path: Path):
        key = str(path.resolve())
        with self._lock:
            removed = self._data.pop(key, None)
        if removed is not None:
            logger.info("Cache invalidated: %s", path.name)

    def invalidate_all(self):
        with self._lock:
            self._data.clear()
        logger.info("Full cache invalidated")


# ─── Singleton ───
_cache = _VaultCache()
_observer: Optional[Observer] = None


def start_watcher():
    """Start the filesystem watcher on vault directories. Call once at startup."""
    global _observer

    if _observer is not None:
        return  # Already running

    handler = _VaultChangeHandler(_cache)
    _observer = Observer()

    # Watch the ATLAS brain directory
    atlas_dir = config.ATLAS_BRAIN_DIR
    if atlas_dir.exists():
        _observer.schedule(handler, str(atlas_dir), recursive=True)
        logger.info("Watching: %s", atlas_dir)

    # Watch additional vault directories that feed ATLAS context
    extra_dirs = [
        config.SESSION_HANDOVER.parent,       # 00 - Context
        config.DECISION_LOG.parent,           # 03 - Ideas & Decisions
        config.VAULT_ROOT / "02 - Research",
        config.VAULT_ROOT / "04 - Execution",
        config.VAULT_ROOT / "05 - Events & Networking",
    ]
    for d in extra_dirs:
        if d.exists():
            _observer.schedule(handler, str(d), recursive=False)
            logger.info("Watching: %s", d)

    _observer.daemon = True
    _observer.start()
    logger.info("Vault watcher started")


def stop_watcher():
    """Stop the filesystem watcher. Call on shutdown."""
    global _observer
    if _observer is not None:
        _observer.stop()
        _observer.join(timeout=5)
        _observer = None
        logger.info("Vault watcher stopped")


# ─── Public read API ───

def read_priorities() -> Optional[str]:
    return _cache.get(config.ATLAS_BRAIN_DIR / "Priorities.md")


def read_context() -> Optional[str]:
    return _cache.get(config.ATLAS_BRAIN_DIR / "Context.md")


def read_quick_reference() -> Optional[str]:
    return _cache.get(config.ATLAS_BRAIN_DIR / "Quick Reference.md")


def read_personal_preferences() -> Optional[str]:
    return _cache.get(config.ATLAS_BRAIN_DIR / "Personal Preferences.md")


def read_email_rules() -> Optional[str]:
    return _cache.get(config.ATLAS_BRAIN_DIR / "Email Rules.md")


def read_session_handover() -> Optional[str]:
    return _cache.get(config.SESSION_HANDOVER)


def read_decision_log() -> Optional[str]:
    return _cache.get(config.DECISION_LOG)


def read_founder_context() -> Optional[str]:
    return _cache.get(config.VAULT_ROOT / "00 - Context" / "Sujay - Founder Context.md")


def read_weekly_plan() -> Optional[str]:
    """Read the most recent weekly plan file."""
    plans_dir = config.VAULT_ROOT / "03 - Ideas & Decisions"
    if not plans_dir.exists():
        return None
    plans = sorted(plans_dir.glob("Weekly Plan - *.md"), reverse=True)
    if plans:
        return _cache.get(plans[0])
    return None


def read_competitive_landscape() -> Optional[str]:
    return _cache.get(config.VAULT_ROOT / "02 - Research" / "Competitive Landscape.md")


def read_discovery_sprint() -> Optional[str]:
    return _cache.get(config.VAULT_ROOT / "04 - Execution" / "30-Day Discovery Sprint.md")


def read_latest_event_scan() -> Optional[str]:
    """Read the most recent event scan file."""
    events_dir = config.VAULT_ROOT / "05 - Events & Networking"
    if not events_dir.exists():
        return None
    scans = sorted(events_dir.glob("Event Scan - *.md"), reverse=True)
    if scans:
        return _cache.get(scans[0])
    return None


def read_file(relative_path: str) -> Optional[str]:
    """Read any file under VAULT_ROOT by relative path."""
    full_path = config.VAULT_ROOT / relative_path
    # Security: ensure path stays within vault
    try:
        full_path.resolve().relative_to(config.VAULT_ROOT.resolve())
    except ValueError:
        logger.warning("Path traversal blocked: %s", relative_path)
        return None
    return _cache.get(full_path)


# ─── Public write API ───

def write_file(relative_path: str, content: str, mode: str = "append") -> bool:
    """Write to a whitelisted vault file. Returns True on success."""
    if relative_path not in config.VAULT_WRITABLE_PATHS:
        logger.warning("Write blocked — path not in whitelist: %s", relative_path)
        return False

    full_path = config.VAULT_ROOT / relative_path
    try:
        if mode == "append":
            with open(full_path, "a", encoding="utf-8") as f:
                f.write(content)
        elif mode == "rewrite":
            full_path.write_text(content, encoding="utf-8")
        else:
            logger.error("Unknown write mode: %s", mode)
            return False

        # Invalidate cache so next read picks up new content
        _cache.invalidate(full_path)
        logger.info("Wrote to %s (mode=%s)", relative_path, mode)
        try:
            from services.agent_registry import registry
            registry.update("library", line=f"Wrote {Path(relative_path).name} ({mode})")
        except Exception:
            pass
        return True
    except Exception as e:
        logger.error("Write failed for %s: %s", relative_path, e)
        return False
