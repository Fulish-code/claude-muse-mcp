"""Claude Code hook: leaves a note in the inbox so Muse finds out what Claude is doing.

Wire it to the `Stop` (Claude finished) and `Notification` (Claude waits for a permission
or an answer) events. It reads the hook event as JSON on stdin and never fails or blocks
Claude: on any problem it exits with 0.
"""
import json
import sys
from pathlib import Path

from claude_muse_mcp.config import data_dir
from claude_muse_mcp.inbox import Inbox

MAX = 300


def note_from(event: dict) -> tuple[str, str] | None:
    name = event.get("hook_event_name")
    folder = Path(str(event.get("cwd", ""))).name or "?"
    if name == "Stop":
        return "claude_done", f"Claude finished in '{folder}'."[:MAX]
    if name == "Notification":
        message = str(event.get("message", "")).strip()
        return "claude_waiting", f"Claude is waiting in '{folder}': {message}"[:MAX]
    return None


def main(raw: str, data: Path | None = None) -> int:
    try:
        note = note_from(json.loads(raw))
        if note:
            Inbox((data or data_dir()) / "inbox.db").add(*note)
    except Exception as e:  # noqa: BLE001 - a hook must never break a Claude session
        print(f"claude-muse-hook: {e}", file=sys.stderr)
    return 0


def cli() -> None:
    sys.exit(main(sys.stdin.read()))


if __name__ == "__main__":
    cli()
