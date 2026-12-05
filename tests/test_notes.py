import json

import pytest

from redline import store as store_mod
from redline.build import BuildState, save_state
from redline.server import create_app
from redline.service import Service
from redline.store import ReviewStore

from conftest import short
from test_server import StubBuilder, local_client


@pytest.fixture
def env(mini_store):
    key = store_mod.register(mini_store.folder)
    save_state(mini_store, BuildState("ok", "old", {}))
    service = Service(builder=StubBuilder())
    return type("Env", (), dict(key=key, service=service, client=local_client(create_app(service)), store=mini_store))


def post(env, path, **body):
    return env.client.post(f"/api/reviews/{env.key}{path}", json=body)


def thread(env, tid):
    return ReviewStore(env.store.folder).thread(tid)


def test_a_note_is_saved_and_not_sent_to_claude(env):
    r = post(env, "/threads", change="A1", text="Check: $\\int_0^1 x\\,dx = 1/2$.", note=True)
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["waiting"] is None and t["state"] == "open"
    assert t["messages"][0]["note"] is True and t["messages"][0]["author"] == "user"
    assert env.service.pending(env.key) == []
    assert env.service.claude(env.key)["waiting"] == 0
    events = [json.loads(line) for line in (env.store.folder / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "note"


def test_a_note_on_a_passage(env):
    passage = {"view": "changes", "page": 1, "quote": "recalls the driver", "rects": [{"x": 100, "y": 200, "w": 80, "h": 10}]}
    t = post(env, "/threads", passage=passage, text="my own calculation", note=True).json()
    assert t["id"] == "p1" and t["waiting"] is None and t["messages"][0]["note"] is True
    assert env.service.pending(env.key) == []


def test_a_note_does_not_clear_or_create_a_question(env):
    post(env, "/threads", change="A1", text="a question")
    post(env, "/threads/c:A1/messages", author="user", text="a note beside it", note=True)
    assert thread(env, "c:A1").waiting == "claude"
    item = env.service.pending(env.key)[0]
    assert short(item["token"]) == "comment:c:A1:m1"  # the note is not a new question
    assert "[m2 user note" in item["text"] and "a note beside it" in item["text"]
    assert f"redline reply {env.key} c:A1 --answers m1" in item["text"]
    # a reply that has seen the question clears it, even though a note came later
    done = post(env, "/threads/c:A1/messages", author="claude", text="answer", answers="m1").json()
    assert done["waiting"] == "user"


def test_a_note_in_an_answered_thread_leaves_it_as_it_was(env):
    post(env, "/threads", change="A1", text="q")
    post(env, "/threads/c:A1/messages", author="claude", text="a", answers="m1")
    post(env, "/threads/c:A1/seen")
    after = post(env, "/threads/c:A1/messages", author="user", text="noted", note=True).json()
    assert after["waiting"] is None
    assert env.service.pending(env.key) == []


def test_edit_and_delete_a_note(env):
    post(env, "/threads", change="A2", text="first", note=True)
    post(env, "/threads/c:A2/messages", author="user", text="second", note=True)
    r = env.client.put(f"/api/reviews/{env.key}/threads/c:A2/messages/m1", json={"text": "first, corrected"})
    assert r.status_code == 200 and r.json()["messages"][0]["text"] == "first, corrected"
    assert thread(env, "c:A2").messages[0].text == "first, corrected"
    assert env.client.put(f"/api/reviews/{env.key}/threads/c:A2/messages/m1", json={"text": "  "}).status_code == 422
    assert env.client.delete(f"/api/reviews/{env.key}/threads/c:A2/messages/m1").status_code == 200
    assert [m.id for m in thread(env, "c:A2").messages] == ["m2"]
    # a new message never reuses an id
    post(env, "/threads/c:A2/messages", author="user", text="third", note=True)
    assert [m.id for m in thread(env, "c:A2").messages] == ["m2", "m3"]
    env.client.delete(f"/api/reviews/{env.key}/threads/c:A2/messages/m2")
    env.client.delete(f"/api/reviews/{env.key}/threads/c:A2/messages/m3")
    assert ReviewStore(env.store.folder).threads == []  # an empty thread is removed


def test_only_notes_can_be_edited_but_any_message_can_be_deleted(env):
    post(env, "/threads", change="A1", text="a question to Claude")
    post(env, "/threads/c:A1/messages", author="claude", text="answer", answers="m1")
    base = f"/api/reviews/{env.key}/threads/c:A1/messages"
    assert env.client.put(f"{base}/m1", json={"text": "rewritten"}).status_code == 409
    assert env.client.put(f"{base}/m2", json={"text": "rewritten"}).status_code == 409
    assert env.client.delete(f"{base}/m9").status_code == 404
    assert env.client.delete(f"{base}/m2").status_code == 200  # Claude's answer can be dropped
    assert [m.text for m in thread(env, "c:A1").messages] == ["a question to Claude"]
    events = [json.loads(line) for line in (env.store.folder / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "message-deleted" and events[-1]["text"] == "answer"  # recoverable from the log


def test_deleting_the_question_means_nothing_is_owed(env):
    post(env, "/threads", change="A1", text="never mind this")
    assert len(env.service.pending(env.key)) == 1
    env.client.delete(f"/api/reviews/{env.key}/threads/c:A1/messages/m1")
    assert env.service.pending(env.key) == []
    assert ReviewStore(env.store.folder).threads == []


def test_deleting_an_unread_reply_clears_the_marker(env):
    post(env, "/threads", change="A1", text="q")
    post(env, "/threads/c:A1/messages", author="claude", text="a", answers="m1")
    assert thread(env, "c:A1").waiting == "user"
    env.client.delete(f"/api/reviews/{env.key}/threads/c:A1/messages/m2")
    t = thread(env, "c:A1")
    assert t.waiting is None  # the question was answered once; deleting the answer does not ask it again
    assert env.service.pending(env.key) == []


def test_keeping_an_answer_as_a_note_makes_it_yours_to_edit(env):
    post(env, "/threads", change="A1", text="what is it?")
    post(env, "/threads/c:A1/messages", author="claude", text="A long answer. With a second sentence.", answers="m1")
    r = post(env, "/threads/c:A1/messages/m2/keep")
    assert r.status_code == 200
    m = thread(env, "c:A1").messages[1]
    assert m.note is True and m.origin == "claude" and m.author == "user"
    edited = env.client.put(f"/api/reviews/{env.key}/threads/c:A1/messages/m2", json={"text": "A long answer."})
    assert edited.status_code == 200 and thread(env, "c:A1").messages[1].text == "A long answer."
    assert thread(env, "c:A1").waiting is None and env.service.pending(env.key) == []
    assert post(env, "/threads/c:A1/messages/m2/keep").status_code == 409  # already a note


def test_keeping_my_own_question_as_a_note_stops_it_being_asked(env):
    post(env, "/threads", change="A2", text="actually just a reminder to myself")
    post(env, "/threads/c:A2/messages/m1/keep")
    t = thread(env, "c:A2")
    assert t.messages[0].note is True and t.messages[0].origin is None and t.waiting is None
    assert env.service.pending(env.key) == []


def test_who_resolved_a_thread_is_recorded(env):
    post(env, "/threads", change="A1", text="q")
    by_claude = post(env, "/threads/c:A1/messages", author="claude", text="a", answers="m1", resolve=True).json()
    assert by_claude["state"] == "resolved" and by_claude["resolved_by"] == "claude"
    reopened = post(env, "/threads/c:A1/resolve", resolved=False).json()
    assert reopened["state"] == "open" and reopened["resolved_by"] is None
    by_user = post(env, "/threads/c:A1/resolve", resolved=True).json()
    assert by_user["state"] == "resolved" and by_user["resolved_by"] == "user"
    again = post(env, "/threads", change="A1", text="one more").json()
    assert again["state"] == "open" and again["resolved_by"] is None


def test_a_new_comment_after_a_thread_was_deleted_is_a_new_item(env):
    """Review finding I1 (later review): a listening session must be told, even though the ids repeat."""
    post(env, "/threads", change="A1", text="first life")
    first = env.service.pending(env.key)[0]["token"]
    env.client.delete(f"/api/reviews/{env.key}/threads/c:A1/messages/m1")
    assert env.service.pending(env.key) == []
    import time as _t
    _t.sleep(1.1)  # tokens carry the message's time, to the second
    post(env, "/threads", change="A1", text="second life")
    second = env.service.pending(env.key)[0]["token"]
    assert second != first
    assert [i["token"] for i in env.service.wait(env.key, {first}, timeout=0.5)] == [second]


def test_edits_and_keeps_leave_the_earlier_text_in_the_log(env):
    """Review finding M1 (later review)."""
    post(env, "/threads", change="A1", text="q")
    post(env, "/threads/c:A1/messages", author="claude", text="The original answer.", answers="m1")
    post(env, "/threads/c:A1/messages/m2/keep")
    env.client.put(f"/api/reviews/{env.key}/threads/c:A1/messages/m2", json={"text": "Trimmed."})
    log = (env.store.folder / "events.jsonl").read_text()
    assert log.count("The original answer.") >= 2  # recorded when kept and again when edited


def test_a_withdrawn_change_can_be_restored_by_the_user(env):
    """Review finding I6 (later review)."""
    assert post(env, "/changes/A2/withdraw", note="taken back").json()["status"] == "superseded"
    r = env.client.post(f"/api/reviews/{env.key}/changes/A2/decision", json={"status": "proposed"})
    assert r.status_code == 200 and r.json()["status"] == "proposed"
    env.store.change("A1").status = "applied"
    assert env.client.post(f"/api/reviews/{env.key}/changes/A2/decision", json={"status": "approved"}).status_code == 200


def test_change_ids_are_checked(env):
    """Review finding M5 (later review)."""
    edits = [{"old": "which exist for every positive time", "new": "which exist always"}]
    for bad in ("x/y", "", "a b", "é", "x" * 40):
        r = post(env, "/changes", change={"id": bad, "kind": "fix", "where": "w", "why": "y", "edits": edits})
        assert r.status_code == 409, bad
    assert post(env, "/changes", change={"id": "N-1.a_b", "kind": "fix", "where": "w", "why": "y", "edits": edits}).status_code == 200
