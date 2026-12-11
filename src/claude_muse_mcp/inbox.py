"""Inbox: notes that Claude Code (or this server) leaves for Muse.

Muse cannot receive webhooks, so it polls `inbox_read`. Delivery is at-least-once:
a note is repeated until Muse acknowledges it with the highest id it received.
Everything returned here leaves your machine, so notes are kept short.
"""
import os
import sqlite3
import time
from pathlib import Path

MAX_TEXT = 500


class Inbox:
    def __init__(self, path: Path):
        self.path = Path(path)
        with self._connect() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS notes ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
                "kind TEXT NOT NULL, text TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0)"
            )
        os.chmod(self.path, 0o600)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def add(self, kind: str, text: str) -> int:
        with self._connect() as c:
            cur = c.execute(
                "INSERT INTO notes (ts, kind, text) VALUES (?, ?, ?)",
                (time.strftime("%Y-%m-%dT%H:%M:%S%z"), kind, text[:MAX_TEXT]),
            )
            return cur.lastrowid

    def pending(self, ack_up_to: int = 0) -> list[dict]:
        with self._connect() as c:
            if ack_up_to:
                c.execute("UPDATE notes SET delivered = 1 WHERE id <= ?", (ack_up_to,))
            rows = c.execute("SELECT id, ts, kind, text FROM notes WHERE delivered = 0 ORDER BY id").fetchall()
        return [{"id": i, "ts": ts, "kind": k, "text": t} for i, ts, k, t in rows]
