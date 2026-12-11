import asyncio

from fastmcp import Client
from starlette.testclient import TestClient

from claude_muse_mcp.inbox import Inbox
from claude_muse_mcp.server import create_app, create_mcp

KEY = "a-long-random-test-key-1234"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
}


def test_no_key_gets_an_empty_401(tmp_path):
    app = create_app(KEY, Inbox(tmp_path / "i.db"), tmp_path)
    with TestClient(app) as c:
        r = c.post("/mcp", json=INIT, headers=HEADERS)
        assert r.status_code == 401 and r.content == b""


def test_wrong_key_gets_401(tmp_path):
    app = create_app(KEY, Inbox(tmp_path / "i.db"), tmp_path)
    with TestClient(app) as c:
        assert c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer nope"}).status_code == 401


def test_right_key_passes(tmp_path):
    app = create_app(KEY, Inbox(tmp_path / "i.db"), tmp_path)
    with TestClient(app) as c:
        assert c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": f"Bearer {KEY}"}).status_code == 200


def test_foreign_host_is_rejected_even_with_the_key(tmp_path):
    app = create_app(KEY, Inbox(tmp_path / "i.db"), tmp_path, hosts=["mcp.example.com"])
    good = {**HEADERS, "Authorization": f"Bearer {KEY}"}
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.post("/mcp", json=INIT, headers={**good, "Host": "evil.example.org"}).status_code == 421
        assert c.post("/mcp", json=INIT, headers={**good, "Host": "mcp.example.com"}).status_code == 200


def test_rejections_do_not_flood_the_log(tmp_path, caplog):
    app = create_app(KEY, Inbox(tmp_path / "i.db"), tmp_path)
    with caplog.at_level("WARNING", logger="claude_muse_mcp"), TestClient(app) as c:
        for _ in range(200):
            assert c.post("/mcp", json=INIT, headers=HEADERS).status_code == 401
    assert 1 <= len([r for r in caplog.records if "rejected" in r.getMessage()]) <= 3


def test_the_key_is_never_logged(tmp_path, caplog):
    app = create_app(KEY, Inbox(tmp_path / "i.db"), tmp_path)
    with caplog.at_level("DEBUG"), TestClient(app) as c:
        c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": f"Bearer {KEY}x"})
    assert KEY not in caplog.text


def test_short_key_is_refused(tmp_path):
    try:
        create_app("short", Inbox(tmp_path / "i.db"), tmp_path)
    except ValueError:
        return
    raise AssertionError("a short key must be refused")


def test_inbox_tools_round_trip(tmp_path):
    inbox = Inbox(tmp_path / "i.db")
    mcp = create_mcp(inbox, tmp_path)

    async def go():
        async with Client(mcp) as c:
            await c.call_tool("inbox_add", {"text": "hello"})
            first = (await c.call_tool("inbox_read", {})).data
            assert first["notes"][0]["text"] == "hello"
            again = (await c.call_tool("inbox_read", {"ack_up_to": first["notes"][0]["id"]})).data
            assert again["notes"] == []
            names = {t.name for t in await c.list_tools()}
            assert "status" in names and "claude_launch" not in names  # no Jobs wired

    asyncio.run(go())
