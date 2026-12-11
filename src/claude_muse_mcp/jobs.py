"""Claude Code jobs and sessions that Muse controls through this server.

- One-shot jobs: `claude -p` in a detached process. The result is stored in SQLite and the
  full output in a JSON file.
- Long sessions: interactive `claude` inside tmux (`cmm-<name>`). Permission prompts shown by
  Claude are meant to be answered by the human, not by Muse.

Limits: only folders inside the workspace, fixed profiles, never
`--dangerously-skip-permissions`, a cap on open sessions and daily jobs, idle sessions are
closed, and closing a session needs a confirmation code. Everything returned is short,
because it all travels to the cloud service hosting Muse.
"""
import json
import os
import re
import secrets
import shlex
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from claude_muse_mcp.config import data_dir, workspace_dir
from claude_muse_mcp.inbox import Inbox

MAX_INSTRUCTION = 4000
MAX_SESSION_TEXT = 2000
MAX_SUMMARY = 600
MAX_SCREEN = 4000
MAX_SESSIONS = 3
DAILY_LIMIT = int(os.environ.get("CMM_DAILY_LIMIT", "10"))  # jobs spend your Claude plan
IDLE_SECONDS = 8 * 3600
CODE_SECONDS = 120
JOB_TIMEOUT = 30 * 60
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,29}$")
SESSION_NAME = re.compile(r"cmm-[a-z0-9][a-z0-9-]{0,29}")
KEYS = {"Enter", "Escape", "Up", "Down", "Tab", "C-c"}
PROFILES = {"read-only": 12, "edit": 30}  # profile -> max turns; permissions live in profiles/<name>.json


def _run(args: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout or r.stderr or "").strip("\n")


def _spawn(args: list[str], env: dict) -> None:
    subprocess.Popen(args, env={**os.environ, **env}, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Jobs:
    def __init__(self, data: Path, root: Path, profiles: Path, claude: list[str], model: str = "",
                 run=_run, spawn=_spawn, now=time.time):
        self.data, self.root, self.profiles = Path(data), Path(root), Path(profiles)
        self.claude, self.model = list(claude), model
        self._run, self._spawn, self._now = run, spawn, now
        self._closing: dict[str, tuple[str, float]] = {}
        with self._connect() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, idem_key TEXT UNIQUE, folder TEXT NOT NULL, "
                "profile TEXT NOT NULL, instruction TEXT NOT NULL, state TEXT NOT NULL, started REAL NOT NULL, "
                "finished REAL, summary TEXT NOT NULL DEFAULT '', pid INTEGER)"
            )
        os.chmod(self.data / "jobs.db", 0o600)

    @classmethod
    def from_env(cls) -> "Jobs":
        profiles = Path(os.environ.get("CMM_PROFILES", Path(__file__).resolve().parent.parent.parent / "profiles"))
        return cls(data_dir(), workspace_dir(), profiles, [os.environ.get("CMM_CLAUDE", "claude")],
                   os.environ.get("CMM_MODEL", ""))

    def _connect(self):
        return sqlite3.connect(self.data / "jobs.db", timeout=10)

    # ---------- validation ----------
    def _folder(self, name: str) -> Path:
        if not NAME.match(name or ""):
            raise ValueError("invalid folder: use only lowercase letters, digits and hyphens (max 30)")
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        if path.resolve().parent != self.root.resolve():
            raise ValueError("the folder must be directly inside the workspace")
        return path

    def _profile(self, profile: str) -> tuple[Path, int]:
        if profile not in PROFILES or not (self.profiles / f"{profile}.json").is_file():
            raise ValueError(f"unknown profile: use one of {', '.join(sorted(PROFILES))}")
        return self.profiles / f"{profile}.json", PROFILES[profile]

    def _session_name(self, name: str) -> str:
        if not SESSION_NAME.fullmatch(name or ""):
            raise ValueError("invalid session name")
        return name

    # ---------- one-shot jobs ----------
    def launch(self, instruction: str, folder: str, profile: str, key: str = "") -> dict:
        instruction = (instruction or "").strip()
        if not instruction:
            raise ValueError("the instruction is empty")
        if len(instruction) > MAX_INSTRUCTION:
            raise ValueError(f"the instruction is longer than {MAX_INSTRUCTION} characters")
        self._profile(profile)
        if key:
            with self._connect() as c:
                prev = c.execute("SELECT id, state FROM jobs WHERE idem_key = ?", (key,)).fetchone()
            if prev:
                return {"id": prev[0], "state": prev[1], "repeated": True}
        self._folder(folder)
        if self.usage_today()["jobs_today"] >= DAILY_LIMIT:
            raise ValueError(f"daily limit of {DAILY_LIMIT} jobs reached (it protects your Claude plan); resets at midnight")
        job_id = f"cc-{time.strftime('%Y%m%d')}-{secrets.token_hex(3)}"
        with self._connect() as c:
            c.execute(
                "INSERT INTO jobs (id, idem_key, folder, profile, instruction, state, started) VALUES (?,?,?,?,?, 'running', ?)",
                (job_id, key or None, folder, profile, instruction, self._now()),
            )
        try:
            self._spawn([sys.executable, "-m", "claude_muse_mcp.run_job", job_id],
                        {"CMM_DATA_DIR": str(self.data), "CMM_WORKSPACE": str(self.root), "CMM_CLAUDE": self.claude[0],
                         "CMM_PROFILES": str(self.profiles), "CMM_MODEL": self.model})
        except OSError as e:
            self._finish(job_id, "failed", f"could not start: {e}")
            raise ValueError("the job could not be started") from e
        return {"id": job_id, "state": "running"}

    def usage_today(self) -> dict:
        midnight = datetime.fromtimestamp(self._now()).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._connect() as c:
            n = c.execute("SELECT COUNT(*) FROM jobs WHERE started >= ?", (midnight,)).fetchone()[0]
        return {"jobs_today": n, "daily_limit": DAILY_LIMIT}

    def _row(self, job_id: str):
        with self._connect() as c:
            row = c.execute("SELECT id, folder, profile, instruction, state, started, finished, summary, pid FROM jobs WHERE id = ?",
                            (job_id,)).fetchone()
        if not row:
            raise ValueError("no such job")
        return row

    def _finish(self, job_id: str, state: str, summary: str) -> None:
        with self._connect() as c:
            c.execute("UPDATE jobs SET state = ?, finished = ?, summary = ? WHERE id = ?",
                      (state, self._now(), summary[:MAX_SUMMARY], job_id))

    @staticmethod
    def _alive(pid: int | None) -> bool:
        if not pid:
            return False
        if sys.platform == "win32":  # os.kill(pid, 0) would send CTRL_C there; Linux/macOS are the supported platforms
            return True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True

    def status(self, job_id: str) -> dict:
        _, folder, profile, _, state, started, finished, summary, pid = self._row(job_id)
        if state == "running" and self._now() - started > 5 and not self._alive(pid):
            self._finish(job_id, "failed", "interrupted before finishing (restart?)")
            _, _, _, _, state, _, finished, summary, _ = self._row(job_id)
        return {"id": job_id, "state": state, "folder": folder, "profile": profile,
                "seconds": int((finished or self._now()) - started), "summary": summary}

    def run(self, job_id: str) -> None:
        """Runs the job (blocking). Called as `python -m claude_muse_mcp.run_job ID`."""
        with self._connect() as c:
            c.execute("UPDATE jobs SET pid = ? WHERE id = ?", (os.getpid(), job_id))
        _, folder, profile, instruction, *_ = self._row(job_id)
        profile_path, turns = self._profile(profile)
        cmd = [*self.claude, "-p", "--output-format", "json", "--max-turns", str(turns), "--settings", str(profile_path)]
        if self.model:
            cmd += ["--model", self.model]
        try:
            r = subprocess.run(cmd, input=instruction, capture_output=True, text=True,
                               cwd=self._folder(folder), timeout=JOB_TIMEOUT)
        except subprocess.TimeoutExpired:
            self._fail(job_id, f"took longer than {JOB_TIMEOUT // 60} minutes")
            return
        text, error = (r.stdout or "").strip(), r.returncode != 0
        try:
            data = json.loads(text)
            text, error = str(data.get("result", "")), error or bool(data.get("is_error"))
        except (json.JSONDecodeError, AttributeError):
            text = text or (r.stderr or "").strip()
        self._save_output(job_id, r.stdout or "", r.stderr or "")
        if error:
            self._fail(job_id, text or "failed without a message")
        else:
            self._finish(job_id, "done", text)

    def _fail(self, job_id: str, reason: str) -> None:
        self._finish(job_id, "failed", reason)
        Inbox(self.data / "inbox.db").add("job_failed", f"Job {job_id} failed: {reason[:150]}")

    def _save_output(self, job_id: str, out: str, err: str) -> None:
        folder = self.data / "jobs"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / f"{job_id}.json"
        path.write_text(out + "\n--- stderr ---\n" + err)
        os.chmod(path, 0o600)

    # ---------- sessions (tmux) ----------
    def _sessions(self) -> list[dict]:
        code, out = self._run(["tmux", "list-sessions", "-F", "#{session_name}|#{session_activity}|#{pane_current_path}"])
        if code != 0:
            return []
        rows = []
        for line in out.splitlines():
            name, activity, path = (line.split("|", 2) + ["", ""])[:3]
            if name.startswith("cmm-"):
                idle = self._now() - float(activity or 0)
                rows.append({"session": name, "folder": Path(path).name, "idle_min": int(idle // 60), "_sec": idle})
        return rows

    def _close_idle(self) -> None:
        for s in self._sessions():
            if s["_sec"] > IDLE_SECONDS:
                self._run(["tmux", "kill-session", "-t", f"={s['session']}"])

    def _exists(self, name: str) -> str:
        name = self._session_name(name)
        if name not in [s["session"] for s in self._sessions()]:
            raise ValueError("no such session")
        return name

    def open_session(self, folder: str, profile: str = "read-only", name: str = "") -> dict:
        self._close_idle()
        profile_path, _ = self._profile(profile)
        session = self._session_name(f"cmm-{name or folder}")
        active = [s["session"] for s in self._sessions()]
        if session in active:
            raise ValueError("a session with that name already exists")
        if len(active) >= MAX_SESSIONS:
            raise ValueError(f"at most {MAX_SESSIONS} sessions can be open: close one first")
        path = self._folder(folder)
        cmd = [*self.claude, "--settings", str(profile_path)]
        if self.model:
            cmd += ["--model", self.model]
        code, out = self._run(["tmux", "new-session", "-d", "-s", session, "-x", "200", "-y", "50", "-c", str(path), shlex.join(cmd)])
        if code != 0:
            raise ValueError(f"tmux could not open it: {out[:150]}")
        return {"session": session, "folder": folder, "profile": profile}

    def send(self, session: str, text: str = "", key: str = "", enter: bool = True) -> dict:
        session = self._exists(session)
        if not text and not key:
            raise ValueError("nothing to send")
        if len(text) > MAX_SESSION_TEXT:
            raise ValueError(f"the text is longer than {MAX_SESSION_TEXT} characters")
        if key and key not in KEYS:
            raise ValueError(f"key not allowed: use one of {', '.join(sorted(KEYS))}")
        if text:
            self._run(["tmux", "send-keys", "-t", f"={session}:", "-l", text])
            if enter:
                self._run(["tmux", "send-keys", "-t", f"={session}:", "Enter"])
        if key:
            self._run(["tmux", "send-keys", "-t", f"={session}:", key])
        return {"sent": True}

    def read(self, session: str, lines: int = 40) -> dict:
        session = self._exists(session)
        lines = max(1, min(int(lines), 80))
        _, out = self._run(["tmux", "capture-pane", "-p", "-t", f"={session}:", "-S", f"-{lines}"])
        body = "\n".join([ln.rstrip() for ln in out.splitlines() if ln.strip()][-lines:])
        return {"session": session, "screen": body[-MAX_SCREEN:]}

    def list_sessions(self) -> list[dict]:
        self._close_idle()
        return [{k: v for k, v in s.items() if not k.startswith("_")} for s in self._sessions()]

    def close(self, session: str, code: str = "") -> dict:
        session = self._exists(session)
        if not code:
            new = f"{secrets.randbelow(10000):04d}"
            self._closing[session] = (new, self._now() + CODE_SECONDS)
            return {"confirm": new,
                    "message": f"Closing {session} discards its live screen. Ask the user and, if they agree, "
                               f"call again with code={new} (valid for {CODE_SECONDS // 60} min)."}
        expected, expires = self._closing.get(session, ("", 0))
        if not expected or code != expected:
            raise ValueError("wrong confirmation code")
        if self._now() > expires:
            del self._closing[session]
            raise ValueError("the code expired: ask for a new one")
        del self._closing[session]
        self._run(["tmux", "kill-session", "-t", f"={session}"])
        return {"closed": session}
