"""Settings read from environment variables (all prefixed with CMM_)."""
import os
from pathlib import Path


def data_dir() -> Path:
    path = Path(os.environ.get("CMM_DATA_DIR", Path.home() / ".claude-muse-mcp")).expanduser()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def workspace_dir() -> Path:
    default = data_dir() / "workspaces"
    path = Path(os.environ.get("CMM_WORKSPACE", default)).expanduser()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path
