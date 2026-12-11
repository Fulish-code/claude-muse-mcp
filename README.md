# claude-muse-mcp

A small [MCP](https://modelcontextprotocol.io) server that connects **Meta AI's Muse agent** with **Claude Code**, in both directions:

- **Muse → Claude Code:** Muse calls tools to start background Claude Code jobs (`claude -p`), or to open, read, type into and close interactive Claude Code sessions (in `tmux`).
- **Claude Code → Muse:** Claude Code hooks drop short notes in an inbox ("finished", "waiting for a permission", "job failed"). Muse cannot receive webhooks, so it polls the inbox with `inbox_read`.

The server only listens on `127.0.0.1`. You expose it to Muse through an HTTPS tunnel of your choice and protect it with a Bearer API key.

> Status: early (0.1.0). Linux and macOS (needs `tmux` for sessions). Windows works only through WSL.

## Tools

| Tool | What it does |
| --- | --- |
| `status` | Version, uptime, free disk, open sessions, unread notes, jobs used today |
| `inbox_read(ack_up_to)` | Notes left for Muse. Repeated until acknowledged (at-least-once) |
| `inbox_add(text, kind)` | Leave a short note in the inbox |
| `claude_launch(instruction, folder, profile, key)` | Start a background job; `key` makes it idempotent |
| `claude_status(id)` | State (`running`, `done`, `failed`) and a short summary |
| `session_open(folder, profile, name)` | Interactive Claude Code in tmux (max 3) |
| `session_send(session, text, key, enter)` | Type or press an allowed key |
| `session_read(session, lines)` | Last lines of the screen (max 80) |
| `session_list()` | Open sessions and idle time (closed after 8 h idle) |
| `session_close(session, code)` | Two steps: the first call returns a code, the human confirms, then repeat with `code` |

## Safety model

Everything you return to Muse travels to Meta's cloud, and Muse is an LLM that can be prompt-injected. The design assumes that:

- **No free-form shell.** Muse can only run Claude Code with fixed profiles (`profiles/*.json`): `read-only` (read/search only) or `edit` (edit files in one folder, no network, no `sudo`, no `git push`).
- **Never `--dangerously-skip-permissions`.** Permission prompts in sessions are for the human; `session_send` is documented to answer them only with human approval.
- **Folders are confined** to the workspace directory (names are `[a-z0-9-]`, max 30).
- **Limits:** 3 sessions, a daily job cap (`CMM_DAILY_LIMIT`, default 10, so a loop cannot burn your Claude plan), 30-minute job timeout, short responses.
- **Auth:** constant-time Bearer check, empty `401` otherwise, Host/Origin allow-list, rate-limited rejection log.
- **Audit log** of every tool call (arguments trimmed; `code` and `key` values are never written).
- **Local files** (`inbox.db`, `jobs.db`, job output) are created with mode `0600`.
- Secrets live only in the environment / `.env`. Profiles deny reading `.env`, `~/.ssh` and `~/.claude`.

Review the profiles before using them: they are a starting point, not a guarantee.

## Install

```bash
git clone https://github.com/Fulish-code/claude-muse-mcp.git
cd claude-muse-mcp
python -m venv .venv && . .venv/bin/activate
pip install -e .
cp .env.example .env      # then fill CMM_API_KEY
```

Generate the key with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. It must have at least 16 characters.

Requirements: Python 3.10+, the `claude` CLI logged in, and `tmux` if you want sessions.

## Run

```bash
set -a; . ./.env; set +a
claude-muse-mcp
```

The MCP endpoint is `http://127.0.0.1:8765/mcp`. Sending no key (or a wrong one) returns an empty `401`.

### Expose it to Muse

Use any tunnel that terminates HTTPS and forwards to `127.0.0.1:8765`, for example Cloudflare Tunnel, Tailscale Funnel or ngrok. Then add the public host name to `CMM_HOSTS` (comma-separated), otherwise requests are rejected with `421`.

### Connect it in Muse

In Muse, add a custom MCP connector with:

- **URL:** `https://<your-public-host>/mcp`
- **Authentication:** Bearer token = your `CMM_API_KEY`

Paste the key only in the connector's own secure field, never in the chat. Menu names change over time, so follow Meta's current UI.

A good first message for Muse: *"Call `status`, then `inbox_read`. Tell me what you see."*

### Notes from Claude Code to Muse

The profiles already wire the `Stop` and `Notification` hooks to `claude-muse-hook`. To get notes from your own Claude Code sessions too, add the same hooks to your Claude Code settings (see `profiles/read-only.json`). Make sure `claude-muse-hook` is on the `PATH` of the process that runs Claude (activate the virtualenv or use its absolute path) and that `CMM_DATA_DIR` matches the server's.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `CMM_API_KEY` | (required) | Bearer key, 16+ characters |
| `CMM_HOSTS` | `127.0.0.1,localhost` | Accepted Host headers |
| `CMM_PORT` | `8765` | Local port |
| `CMM_DATA_DIR` | `~/.claude-muse-mcp` | Databases and job output |
| `CMM_WORKSPACE` | `<data dir>/workspaces` | Parent of the folders Claude may work in |
| `CMM_CLAUDE` | `claude` | Path to the Claude Code CLI |
| `CMM_MODEL` | (CLI default) | Model for jobs and sessions |
| `CMM_DAILY_LIMIT` | `10` | Jobs per day |
| `CMM_PROFILES` | `./profiles` | Directory with the profile JSON files |

## Development

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT. See [LICENSE](LICENSE).

---

*This project was built with the help of Claude Code.*
