import pytest

from claude_muse_mcp import jobs as jobs_module
from claude_muse_mcp.jobs import Jobs


@pytest.fixture
def env(tmp_path):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    for name in ("read-only", "edit"):
        (profiles / f"{name}.json").write_text("{}")
    calls, spawned = [], []
    state = {"tmux": "", "now": 1_000_000.0}

    def run(args):
        calls.append(args)
        if args[:2] == ["tmux", "list-sessions"]:
            return 0, state["tmux"]
        return 0, ""

    jobs = Jobs(tmp_path / "data", tmp_path / "ws", profiles, ["claude"], run=run,
                spawn=lambda args, env_: spawned.append(args), now=lambda: state["now"])
    (tmp_path / "data").mkdir(exist_ok=True)
    return jobs, calls, spawned, state


@pytest.fixture(autouse=True)
def data_dirs(tmp_path):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "ws").mkdir(exist_ok=True)


def test_launch_validates_and_spawns(env):
    jobs, _, spawned, _ = env
    r = jobs.launch("summarize the README", "demo", "read-only")
    assert r["state"] == "running" and spawned and r["id"] in spawned[0]


def test_launch_rejects_bad_folders_and_profiles(env):
    jobs = env[0]
    for folder in ("../escape", "Has Caps", "", "a/b"):
        with pytest.raises(ValueError):
            jobs.launch("x", folder, "read-only")
    with pytest.raises(ValueError):
        jobs.launch("x", "demo", "root")
    with pytest.raises(ValueError):
        jobs.launch("  ", "demo", "read-only")


def test_idempotency_key_does_not_duplicate(env):
    jobs, _, spawned, _ = env
    a = jobs.launch("x", "demo", "read-only", key="k1")
    b = jobs.launch("x", "demo", "read-only", key="k1")
    assert b["id"] == a["id"] and b["repeated"] and len(spawned) == 1


def test_daily_limit(env, monkeypatch):
    jobs = env[0]
    monkeypatch.setattr(jobs_module, "DAILY_LIMIT", 2)
    jobs.launch("x", "demo", "read-only")
    jobs.launch("y", "demo", "read-only")
    with pytest.raises(ValueError, match="daily limit"):
        jobs.launch("z", "demo", "read-only")


def test_a_dead_job_is_reported_as_failed(env):
    jobs, _, _, state = env
    job_id = jobs.launch("x", "demo", "read-only")["id"]
    state["now"] += 60
    assert jobs.status(job_id)["state"] == "failed"


def test_session_name_and_key_validation(env):
    jobs, _, _, state = env
    state["tmux"] = "cmm-demo|1000000|/ws/demo"
    with pytest.raises(ValueError):
        jobs.send("not-ours", "hi")
    with pytest.raises(ValueError):
        jobs.send("cmm-demo", key="F12")
    assert jobs.send("cmm-demo", "hi") == {"sent": True}


def test_close_needs_the_confirmation_code(env):
    jobs, calls, _, state = env
    state["tmux"] = "cmm-demo|1000000|/ws/demo"
    code = jobs.close("cmm-demo")["confirm"]
    with pytest.raises(ValueError):
        jobs.close("cmm-demo", "0000" if code != "0000" else "1111")
    state["now"] += 500
    with pytest.raises(ValueError, match="expired"):
        jobs.close("cmm-demo", code)
    code = jobs.close("cmm-demo")["confirm"]
    assert jobs.close("cmm-demo", code) == {"closed": "cmm-demo"}
    assert any(c[:2] == ["tmux", "kill-session"] for c in calls)


def test_open_session_limit(env):
    jobs, _, _, state = env
    state["tmux"] = "\n".join(f"cmm-s{i}|1000000|/ws/s{i}" for i in range(3))
    with pytest.raises(ValueError, match="at most"):
        jobs.open_session("demo")
