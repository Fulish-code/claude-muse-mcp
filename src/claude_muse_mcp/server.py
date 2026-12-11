"""MCP server (Streamable HTTP) for Muse. Listens only on 127.0.0.1.

Authentication: API key in `Authorization: Bearer`. Without it the answer is an empty 401.
Expose it to Muse through a tunnel that terminates HTTPS (Cloudflare Tunnel, Tailscale Funnel, ...).
"""
import functools
import hmac
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware as McpMiddleware
from starlette.middleware import Middleware

from claude_muse_mcp.config import data_dir
from claude_muse_mcp.inbox import Inbox
from claude_muse_mcp.jobs import Jobs

VERSION = "0.1.0"
log = logging.getLogger("claude_muse_mcp")
audit = logging.getLogger("claude_muse_mcp.audit")
_STARTED = time.time()


class RequireKey:
    """ASGI middleware: rejects everything that does not carry the right key."""

    def __init__(self, app, key: str):
        self.app = app
        self.expected = f"Bearer {key}".encode()
        self._last_warning = float("-inf")
        self._skipped = 0

    def _warn(self, scope):
        """One warning every 10 s with a count: the URL is public and nobody should be able to flood the log."""
        now = time.monotonic()
        if now - self._last_warning < 10:
            self._skipped += 1
            return
        origin = (scope.get("client") or ("?",))[0]
        log.warning("rejected access from %s to %s (+%d skipped)", origin, scope.get("path"), self._skipped)
        self._last_warning, self._skipped = now, 0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                self._warn(scope)
                await send({"type": "http.response.start", "status": 401, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
        await self.app(scope, receive, send)


def _tmux_sessions() -> int:
    try:
        r = subprocess.run(["tmux", "ls"], capture_output=True, text=True, timeout=3)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return 0
    return len([ln for ln in r.stdout.splitlines() if ln.startswith("cmm-")])


class AuditLog(McpMiddleware):
    """Records every call Muse makes: tool, trimmed arguments, outcome and duration."""

    SECRETS = {"code", "key"}

    @classmethod
    def _summarize(cls, args: dict) -> str:
        parts = []
        for k, v in (args or {}).items():
            v = "***" if k in cls.SECRETS else str(v)
            parts.append(f"{k}={v[:40]}{'...(' + str(len(v)) + ')' if len(v) > 40 else ''}")
        return " ".join(parts)

    async def on_call_tool(self, context, call_next):
        t0 = time.monotonic()
        name, args = context.message.name, self._summarize(context.message.arguments)
        try:
            result = await call_next(context)
        except Exception as e:
            audit.warning("tool %s %s -> ERROR %s (%.0f ms)", name, args, str(e)[:120], (time.monotonic() - t0) * 1000)
            raise
        audit.info("tool %s %s -> ok (%.0f ms)", name, args, (time.monotonic() - t0) * 1000)
        return result


def _validated(f):
    """Validation errors reach Muse with their message instead of an opaque failure."""
    @functools.wraps(f)
    def wrapper(*a, **k):
        try:
            return f(*a, **k)
        except ValueError as e:
            raise ToolError(str(e)) from e

    return wrapper


def create_mcp(inbox: Inbox, data: Path, jobs: Jobs | None = None) -> FastMCP:
    mcp = FastMCP("Claude Muse MCP")
    mcp.add_middleware(AuditLog())

    @mcp.tool
    def status() -> dict:
        """Server health: version, uptime, free disk, open Claude sessions and unread inbox notes."""
        return {
            "service": "ok",
            "version": VERSION,
            "uptime_hours": round((time.time() - _STARTED) / 3600, 1),
            "free_disk_gb": round(shutil.disk_usage(data).free / 1e9, 1),
            "claude_sessions": _tmux_sessions(),
            "pending_notes": len(inbox.pending()),
            **(jobs.usage_today() if jobs else {}),
        }

    @mcp.tool
    def inbox_read(ack_up_to: int = 0) -> dict:
        """Notes left for Muse by Claude Code (finished, waiting for permission, failed job).
        Pass in `ack_up_to` the highest id you already received so it is not repeated;
        if you do not acknowledge, the notes are delivered again."""
        return {"notes": inbox.pending(ack_up_to)}

    @mcp.tool
    @_validated
    def inbox_add(text: str, kind: str = "muse") -> dict:
        """Leaves a short note in the inbox (for example a reminder that a Claude session can read back)."""
        if not (text or "").strip():
            raise ValueError("the note is empty")
        return {"id": inbox.add(kind[:20] or "muse", text.strip())}

    if jobs:
        @mcp.tool
        @_validated
        def claude_launch(instruction: str, folder: str, profile: str = "read-only", key: str = "") -> dict:
            """Starts a background Claude Code job (`claude -p`) and returns its id.
            `folder`: name inside the workspace (lowercase letters, digits, hyphens).
            `profile`: read-only (read and search only) or edit (edit files in that folder).
            `key`: optional; repeating the call with the same key does not duplicate the job."""
            return jobs.launch(instruction, folder, profile, key)

        @mcp.tool
        @_validated
        def claude_status(id: str) -> dict:
            """State of a job (running, done or failed) and a short summary of its result."""
            return jobs.status(id)

        @mcp.tool
        @_validated
        def session_open(folder: str, profile: str = "read-only", name: str = "") -> dict:
            """Opens an interactive Claude Code session in tmux (`cmm-<name>`). At most 3 at a time."""
            return jobs.open_session(folder, profile, name)

        @mcp.tool
        @_validated
        def session_send(session: str, text: str = "", key: str = "", enter: bool = True) -> dict:
            """Types into the session (`text`, plus Enter if `enter`) or presses a key (Enter, Escape, Up, Down, Tab, C-c).
            Use it to answer a permission prompt ONLY if the human approved it."""
            return jobs.send(session, text, key, enter)

        @mcp.tool
        @_validated
        def session_read(session: str, lines: int = 40) -> dict:
            """Last lines of the session screen (max 80): what Claude is doing or which permission it asks for."""
            return jobs.read(session, lines)

        @mcp.tool
        @_validated
        def session_list() -> list[dict]:
            """Open sessions, their folder and idle minutes (they close by themselves after 8 h)."""
            return jobs.list_sessions()

        @mcp.tool
        @_validated
        def session_close(session: str, code: str = "") -> dict:
            """Closes a session. The first call returns a code: ask the human and repeat the call with `code`."""
            return jobs.close(session, code)

    return mcp


def create_app(key: str, inbox: Inbox, data: Path, hosts: list[str] | None = None, jobs: Jobs | None = None):
    if not key or len(key) < 16:
        raise ValueError("CMM_API_KEY is missing or too short (use at least 16 characters)")
    mcp = create_mcp(inbox, data, jobs)
    return mcp.http_app(
        path="/mcp",
        middleware=[Middleware(RequireKey, key=key)],
        allowed_hosts=hosts,
        host_origin_protection=bool(hosts),  # with a host list, foreign Host/Origin headers get a 421
    )


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    import uvicorn

    data = data_dir()
    hosts = [h.strip() for h in os.environ.get("CMM_HOSTS", "").split(",") if h.strip()] or ["127.0.0.1", "localhost"]
    app = create_app(os.environ.get("CMM_API_KEY", ""), Inbox(data / "inbox.db"), data, hosts, Jobs.from_env())
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("CMM_PORT", "8765")), log_level="info")


if __name__ == "__main__":
    sys.exit(main())
