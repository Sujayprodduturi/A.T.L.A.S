"""ATLAS vNext — Async wrapper around the native T3 Code CLI (`t3.cmd`).

Provides clean Python coroutines for launching, messaging, inspecting, and listing
T3 Code threads. Messages are piped via UTF-8 stdin (`-`) so multi-line prompts,
quotes, and non-ASCII characters never get mangled by Windows `cmd.exe`.

Exit code mapping for `--wait` commands:
  0 -> "completed"
  1 -> "failed"
  2 -> "waiting_for_answer"
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Optional

from config import T3_CLI_PATH

logger = logging.getLogger("atlas.t3_bridge")

DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_WAIT_TIMEOUT_SECONDS = 86400.0  # 24 hours for long multi-stage production sessions
T3_SERVER_HOST = "127.0.0.1"
T3_SERVER_PORT = 3773
TRANSIENT_RETRY_DELAYS = (5.0, 15.0, 30.0)


def _is_transient_conn_error(text: str) -> bool:
    low = (text or "").lower()
    return any(
        needle in low
        for needle in (
            "could not reach the t3 code server",
            "fetch failed",
            "econnrefused",
            "econnreset",
            "socket hang up",
        )
    )


async def is_server_reachable(timeout: float = 3.0) -> bool:
    """Fast TCP probe to verify the local T3 Code server (`127.0.0.1:3773`) is accepting connections."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(T3_SERVER_HOST, T3_SERVER_PORT),
            timeout=timeout,
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


class T3BridgeError(RuntimeError):
    """Raised when the T3 CLI invocation fails unexpectedly."""


class T3BridgeTimeoutError(T3BridgeError):
    """Raised when a `--wait` subprocess exceeds its timeout (thread may still be running)."""


def _build_cmd(args: list[str], cli_path: Optional[str] = None) -> list[str]:
    """Build subprocess argv, handling Windows `.cmd`/`.bat` wrappers cleanly."""
    exe = cli_path or T3_CLI_PATH
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        return [comspec, "/c", exe, *args]
    return [exe, *args]


def _map_wait_status(returncode: int) -> str:
    if returncode == 0:
        return "completed"
    if returncode == 2:
        return "waiting_for_answer"
    return "failed"


def _parse_json_stdout(stdout_text: str) -> Any:
    """Parse JSON from CLI stdout, tolerating leading/trailing non-JSON log lines."""
    text = stdout_text.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Fallback: locate the first JSON object or array
        for idx, ch in enumerate(text):
            if ch in "{[":
                try:
                    return json.loads(text[idx:])
                except json.JSONDecodeError:
                    continue
        return {"raw_stdout": text}


async def _run_cli(
    args: list[str],
    *,
    stdin_text: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    cli_path: Optional[str] = None,
) -> tuple[int, Any, str]:
    """Execute the T3 CLI asynchronously and return (returncode, parsed_json, stderr)."""
    cmd = _build_cmd(args, cli_path=cli_path)
    logger.debug("Running T3 CLI: %s", " ".join(cmd))

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE if stdin_text is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except FileNotFoundError as exc:
        raise T3BridgeError(f"T3 CLI not found at {cli_path or T3_CLI_PATH}") from exc

    stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(input=stdin_bytes),
            timeout=timeout,
        )
    except asyncio.TimeoutError as exc:
        try:
            proc.kill()
            await proc.communicate()
        except Exception:
            pass
        raise T3BridgeTimeoutError(f"T3 CLI timed out after {timeout:.0f}s: {' '.join(args[:3])}") from exc

    stdout_text = stdout_bytes.decode("utf-8", errors="replace")
    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    payload = _parse_json_stdout(stdout_text)
    return proc.returncode or 0, payload, stderr_text


async def start_thread(
    project: str,
    message: str,
    title: Optional[str] = None,
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    options: Optional[dict[str, str]] = None,
    output_schema_path: Optional[str | Path] = None,
    wait: bool = False,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Start a new T3 thread in `project`.

    When `wait=False`, returns immediately with `threadId`, `link`, and `status="started"`.
    When `wait=True`, blocks until the turn finishes and maps exit codes:
      0 -> "completed", 1 -> "failed", 2 -> "waiting_for_answer".
    """
    args: list[str] = ["thread", "start"]
    if title:
        args.extend(["--title", title])
    if provider:
        args.extend(["--provider", provider])
    if model:
        args.extend(["--model", model])
    if options and provider and model:
        for key, val in options.items():
            args.extend(["--option", f"{key}={val}"])
    if output_schema_path:
        schema_p = Path(output_schema_path)
        if schema_p.exists():
            args.extend(["--output-schema", str(schema_p)])
        else:
            logger.warning("Output schema path does not exist, skipping: %s", schema_p)
    if wait:
        args.append("--wait")
    args.append("--json")
    # Positional args: <project> <message> ('-' reads UTF-8 from stdin)
    args.extend([project, "-"])

    effective_timeout = (
        timeout
        if timeout is not None
        else (DEFAULT_WAIT_TIMEOUT_SECONDS if wait else DEFAULT_TIMEOUT_SECONDS)
    )
    rc, payload, stderr = await _run_cli(args, stdin_text=message, timeout=effective_timeout)
    for delay in TRANSIENT_RETRY_DELAYS:
        if rc == 0 or not _is_transient_conn_error(f"{stderr} {payload}"):
            break
        logger.warning("T3 server unreachable on start_thread; retrying in %.0fs...", delay)
        await asyncio.sleep(delay)
        rc, payload, stderr = await _run_cli(args, stdin_text=message, timeout=effective_timeout)

    if not wait and rc != 0:
        raise T3BridgeError(
            f"t3 thread start failed (rc={rc}): {stderr or payload}"
        )

    result = payload if isinstance(payload, dict) else {"data": payload}
    thread_obj = result.get("thread") if isinstance(result.get("thread"), dict) else {}
    thread_id = result.get("threadId") or thread_obj.get("threadId") or result.get("id") or ""
    link = result.get("link") or thread_obj.get("link") or ""

    return {
        "thread_id": thread_id,
        "link": link,
        "status": _map_wait_status(rc) if wait else "started",
        "exit_code": rc,
        "output": result.get("output"),
        "reply": result.get("reply") or result.get("text") or "",
        "raw": result,
        "stderr": stderr,
    }


async def send_message(
    thread_id: str,
    message: str,
    *,
    output_schema_path: Optional[str | Path] = None,
    wait: bool = False,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Send a follow-up message (revision, approval, schedule order) to a T3 thread."""
    args: list[str] = ["thread", "send"]
    if output_schema_path:
        schema_p = Path(output_schema_path)
        if schema_p.exists():
            args.extend(["--output-schema", str(schema_p)])
    if wait:
        args.append("--wait")
    args.append("--json")
    args.extend([thread_id, "-"])

    effective_timeout = (
        timeout
        if timeout is not None
        else (DEFAULT_WAIT_TIMEOUT_SECONDS if wait else DEFAULT_TIMEOUT_SECONDS)
    )
    rc, payload, stderr = await _run_cli(args, stdin_text=message, timeout=effective_timeout)
    for delay in TRANSIENT_RETRY_DELAYS:
        if rc == 0 or not _is_transient_conn_error(f"{stderr} {payload}"):
            break
        logger.warning("T3 server unreachable on send_message; retrying in %.0fs...", delay)
        await asyncio.sleep(delay)
        rc, payload, stderr = await _run_cli(args, stdin_text=message, timeout=effective_timeout)

    if not wait and rc != 0:
        raise T3BridgeError(
            f"t3 thread send failed (rc={rc}): {stderr or payload}"
        )

    result = payload if isinstance(payload, dict) else {"data": payload}
    return {
        "thread_id": thread_id,
        "status": _map_wait_status(rc) if wait else "sent",
        "exit_code": rc,
        "output": result.get("output"),
        "reply": result.get("reply") or result.get("text") or "",
        "raw": result,
        "stderr": stderr,
    }


async def show_thread(
    thread_id: str,
    *,
    messages: int = 10,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Read a thread's state and latest `messages`."""
    args = ["thread", "show", thread_id, "--messages", str(messages), "--json"]
    rc, payload, stderr = await _run_cli(args, timeout=timeout)
    if rc != 0:
        raise T3BridgeError(f"t3 thread show failed (rc={rc}): {stderr or payload}")

    result = payload if isinstance(payload, dict) else {}
    thread = result.get("thread") if isinstance(result.get("thread"), dict) else {}
    msgs = result.get("messages") if isinstance(result.get("messages"), list) else []
    return {
        "thread_id": thread.get("threadId", thread_id),
        "title": thread.get("title", ""),
        "link": thread.get("link", ""),
        "status": thread.get("status", "unknown"),
        "pending_request_count": thread.get("pendingRequestCount", 0),
        "latest_run_id": thread.get("latestRunId"),
        "active_run_id": thread.get("activeRunId"),
        "messages": msgs,
        "error": result.get("error"),
        "raw": result,
    }


async def list_threads(
    project: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """List threads in `project`, newest first."""
    args = ["thread", "list", "--project", project, "--json"]
    rc, payload, stderr = await _run_cli(args, timeout=timeout)
    if rc != 0:
        raise T3BridgeError(f"t3 thread list failed (rc={rc}): {stderr or payload}")
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("threads"), list):
        return payload["threads"]
    return []
