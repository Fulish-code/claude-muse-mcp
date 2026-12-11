from claude_muse_mcp.hook import main, note_from
from claude_muse_mcp.inbox import MAX_TEXT, Inbox


def test_notes_repeat_until_acknowledged(tmp_path):
    inbox = Inbox(tmp_path / "inbox.db")
    a, b = inbox.add("x", "one"), inbox.add("x", "two")
    assert [n["id"] for n in inbox.pending()] == [a, b]
    assert [n["id"] for n in inbox.pending()] == [a, b]
    assert [n["id"] for n in inbox.pending(ack_up_to=a)] == [b]
    assert inbox.pending(ack_up_to=b) == []


def test_notes_are_truncated(tmp_path):
    inbox = Inbox(tmp_path / "inbox.db")
    inbox.add("x", "a" * 5000)
    assert len(inbox.pending()[0]["text"]) == MAX_TEXT


def test_stop_event_makes_a_note():
    kind, text = note_from({"hook_event_name": "Stop", "cwd": "/work/demo"})
    assert kind == "claude_done" and "demo" in text


def test_notification_event_includes_the_message():
    kind, text = note_from({"hook_event_name": "Notification", "cwd": "/work/demo", "message": "needs permission"})
    assert kind == "claude_waiting" and "needs permission" in text


def test_unknown_event_is_ignored():
    assert note_from({"hook_event_name": "Other"}) is None


def test_hook_never_fails_on_garbage(tmp_path):
    assert main("not json", tmp_path) == 0


def test_hook_writes_to_the_inbox(tmp_path):
    assert main('{"hook_event_name": "Stop", "cwd": "/w/demo"}', tmp_path) == 0
    assert "demo" in Inbox(tmp_path / "inbox.db").pending()[0]["text"]
