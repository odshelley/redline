import json
import threading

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


def saved_threads(env):
    return json.loads((env.store.folder / "threads.json").read_text())


def test_a_comment_opens_the_change_thread_and_waits_on_claude(env):
    r = post(env, "/threads", change="A1", text="Why not keep the reference?")
    assert r.status_code == 200
    t = r.json()
    assert t["id"] == "c:A1" and t["anchor"] == {"change": "A1"}
    assert t["state"] == "open" and t["waiting"] == "claude"
    assert [(m["author"], m["text"]) for m in t["messages"]] == [("user", "Why not keep the reference?")]
    assert t["messages"][0]["id"] == "m1" and t["messages"][0]["time"]
    assert saved_threads(env)[0]["messages"][0]["text"] == "Why not keep the reference?"
    assert env.client.get(f"/api/reviews/{env.key}").json()["threads"][0]["id"] == "c:A1"


def test_comments_append_in_order(env):
    post(env, "/threads", change="A1", text="first")
    post(env, "/threads", change="A1", text="second")
    t = saved_threads(env)
    assert len(t) == 1 and [m["text"] for m in t[0]["messages"]] == ["first", "second"]
    assert [m["id"] for m in t[0]["messages"]] == ["m1", "m2"]


def test_reply_hands_the_thread_back_to_the_user(env):
    post(env, "/threads", change="A1", text="q")
    r = post(env, "/threads/c:A1/messages", author="claude", text="Because $a_s$ suffices.")
    assert r.status_code == 200 and r.json()["waiting"] == "user"
    assert r.json()["messages"][-1]["author"] == "claude"


def test_reply_with_resolve_closes_the_thread_and_a_new_comment_reopens_it(env):
    post(env, "/threads", change="A1", text="q")
    r = post(env, "/threads/c:A1/messages", author="claude", text="done", resolve=True).json()
    assert r["state"] == "resolved" and r["waiting"] is None
    again = post(env, "/threads", change="A1", text="one more thing").json()
    assert again["state"] == "open" and again["waiting"] == "claude"


def test_seen_clears_only_a_reply_that_was_waiting_on_the_user(env):
    post(env, "/threads", change="A1", text="q")
    assert post(env, "/threads/c:A1/seen").json()["waiting"] == "claude"
    post(env, "/threads/c:A1/messages", author="claude", text="a")
    assert post(env, "/threads/c:A1/seen").json()["waiting"] is None


def test_user_can_resolve_and_reopen(env):
    post(env, "/threads", change="A1", text="q")
    assert post(env, "/threads/c:A1/resolve", resolved=True).json()["state"] == "resolved"
    assert post(env, "/threads/c:A1/resolve", resolved=True).json()["waiting"] is None
    assert post(env, "/threads/c:A1/resolve", resolved=False).json()["state"] == "open"


def test_unknown_change_or_thread_and_blank_text(env):
    assert post(env, "/threads", change="nope", text="q").status_code == 404
    assert post(env, "/threads/c:A9/messages", author="claude", text="a").status_code == 404
    assert post(env, "/threads", change="A1", text="   ").status_code == 422
    assert post(env, "/threads/c:A1/messages", author="robot", text="a").status_code == 422
    assert not (env.store.folder / "threads.json").exists() or saved_threads(env) == []


def test_threads_survive_a_restart_and_are_logged(env):
    post(env, "/threads", change="A2", text="keep me")
    fresh = local_client(create_app(Service(builder=StubBuilder())))
    assert fresh.get(f"/api/reviews/{env.key}").json()["threads"][0]["messages"][0]["text"] == "keep me"
    events = [json.loads(line) for line in (env.store.folder / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "comment" and events[-1]["thread"] == "c:A2"


def test_ten_comments_at_once_all_persist(env):
    def send(i):
        post(env, "/threads", change="A3", text=f"comment {i}")

    workers = [threading.Thread(target=send, args=(i,)) for i in range(10)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    texts = sorted(m["text"] for m in saved_threads(env)[0]["messages"])
    assert texts == sorted(f"comment {i}" for i in range(10))
    assert len({m["id"] for m in saved_threads(env)[0]["messages"]}) == 10


def test_a_comment_emits_a_review_event(env):
    q = env.service.subscribe()
    post(env, "/threads", change="A1", text="q")
    assert q.get(timeout=2) == {"type": "review", "key": env.key}


def test_a_reply_does_not_clear_a_newer_comment_it_never_saw(env):
    """Review finding I2."""
    post(env, "/threads", change="A1", text="first question")
    post(env, "/threads", change="A1", text="second question")
    late = post(env, "/threads/c:A1/messages", author="claude", text="answer to the first", answers="m1", resolve=True).json()
    assert late["waiting"] == "claude" and late["state"] == "open"
    assert [short(i["token"]) for i in env.service.pending(env.key)] == ["comment:c:A1:m2"]
    done = post(env, "/threads/c:A1/messages", author="claude", text="answer to the second", answers="m2").json()
    assert done["waiting"] == "user"
    assert env.service.pending(env.key) == []


def test_reply_naming_an_unknown_message_is_refused(env):
    post(env, "/threads", change="A1", text="q")
    assert post(env, "/threads/c:A1/messages", author="claude", text="a", answers="m9").status_code == 422
    assert len(saved_threads(env)[0]["messages"]) == 1


def test_decision_on_a_version_that_was_revised_is_refused(env):
    """Review finding M1: an approval must be for the version that was on screen."""
    url = f"/api/reviews/{env.key}/changes/A1"
    post(env, "/changes/A1/revise", edits=[{"old": "its representation holds almost surely.", "new": "its representation holds on paths."}])
    stale = env.client.post(f"{url}/decision", json={"status": "approved", "version": 1})
    assert stale.status_code == 409 and "version 2" in stale.json()["detail"]
    assert ReviewStore(env.store.folder).change("A1").status == "proposed"
    assert env.client.post(f"{url}/decision", json={"status": "approved", "version": 2}).status_code == 200
    assert env.client.post(f"{url}/decision", json={"status": "proposed"}).status_code == 200  # no version: accepted, as from the command line


def test_withdraw_takes_a_change_out_and_tells_the_thread(env):
    """Review finding M9."""
    r = post(env, "/changes/A4/withdraw", note="Not needed after all.")
    assert r.status_code == 200 and r.json()["status"] == "superseded"
    s = ReviewStore(env.store.folder)
    assert s.change("A4").status == "superseded" and s.thread("c:A4").messages[-1].text == "Not needed after all."
    assert post(env, "/changes/A4/withdraw").status_code == 409   # already withdrawn
    # the user can bring a withdrawn change back
    assert env.client.post(f"/api/reviews/{env.key}/changes/A4/decision", json={"status": "proposed"}).status_code == 200


def test_malformed_revise_is_a_clean_refusal(env):
    """Review finding M7."""
    r = post(env, "/changes/A1/revise", edits=[{"new": "no old text"}])
    assert r.status_code == 409 and "edit" in r.json()["detail"]
