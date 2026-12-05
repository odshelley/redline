import json

import pytest
from click.testing import CliRunner

from redline import cli, store as store_mod
from redline.build import BuildState, save_state
from redline.server import create_app
from redline.service import Service
from redline.store import ReviewStore

from test_server import StubBuilder, local_client


@pytest.fixture
def env(mini_store):
    key = store_mod.register(mini_store.folder)
    save_state(mini_store, BuildState("ok", "old", {}))
    builder = StubBuilder()
    service = Service(builder=builder)
    return type("Env", (), dict(key=key, service=service, builder=builder, client=local_client(create_app(service)), store=mini_store))


def post(env, path, **body):
    return env.client.post(f"/api/reviews/{env.key}{path}", json=body)


def saved(env):
    return ReviewStore(env.store.folder)


NEW_A1 = [{"old": "its representation holds almost surely.", "new": "its representation holds along every path."}]


def test_revise_replaces_the_edits_and_keeps_the_history(env):
    env.client.post(f"/api/reviews/{env.key}/changes/A1/decision", json={"status": "rejected"})
    env.service.wait_idle(env.key)
    builds = len(env.builder.calls)
    r = post(env, "/changes/A1/revise", edits=NEW_A1, why="Clearer wording.", note="Reworded as you asked.")
    assert r.status_code == 200, r.text
    c = saved(env).change("A1")
    assert c.version == 2 and c.status == "proposed" and c.why == "Clearer wording."
    assert c.edits[0].new == "its representation holds along every path."
    assert len(c.history) == 1 and c.history[0]["version"] == 1
    assert c.history[0]["edits"][0]["new"] == "its representation holds pathwise."
    assert c.history[0]["why"].startswith("'Almost surely'")
    thread = saved(env).thread("c:A1")
    assert thread.messages[-1].author == "claude" and thread.messages[-1].text == "Reworded as you asked."
    assert thread.waiting == "user"
    env.service.wait_idle(env.key)
    assert len(env.builder.calls) == builds + 1


def test_revise_that_does_not_match_changes_nothing(env):
    r = post(env, "/changes/A1/revise", edits=[{"old": "text that is not there", "new": "x"}])
    assert r.status_code == 409 and "found 0" in r.json()["detail"]
    c = saved(env).change("A1")
    assert c.version == 1 and c.edits[0].new == "its representation holds pathwise." and c.history == []
    assert saved(env).threads == []


def test_revise_is_checked_against_the_text_at_the_change_position(env):
    # A4's first edit matches text that only exists after A1.
    ok = post(env, "/changes/A4/revise", edits=[{"old": "holds pathwise", "new": "holds on paths"}])
    assert ok.status_code == 200, ok.text
    # A1's edits are matched before A4, so A4's wording is not there yet.
    bad = post(env, "/changes/A1/revise", edits=[{"old": "holds on paths", "new": "x"}])
    assert bad.status_code == 409


def test_revise_clears_a_conflict(env):
    env.store.change("A4").conflict = "edit 1: found 0, expected 1"
    env.store.save()
    fresh = local_client(create_app(Service(builder=StubBuilder())))
    r = fresh.post(f"/api/reviews/{env.key}/changes/A4/revise", json={"edits": [{"old": "random-bridge like", "new": "bridge-like"}], "note": "rebased"})
    assert r.status_code == 200 and saved(env).change("A4").conflict is None


def test_applied_change_cannot_be_revised(env):
    env.store.change("A1").status = "applied"
    env.store.save()
    fresh = local_client(create_app(Service(builder=StubBuilder())))
    assert fresh.post(f"/api/reviews/{env.key}/changes/A1/revise", json={"edits": NEW_A1}).status_code == 409


NEW_CHANGE = {"id": "N1", "kind": "clarity", "where": "Paragraph two", "why": "Shorter.", "edits": [{"old": "which exist for every positive time", "new": "which exist for all $t>0$"}]}


def test_propose_appends_by_default_and_opens_a_thread_with_the_note(env):
    r = post(env, "/changes", change=NEW_CHANGE, note="Following your comment on paragraph two.")
    assert r.status_code == 200, r.text
    s = saved(env)
    assert [c.id for c in s.changes] == ["A1", "A2", "A3", "A4", "N1"]
    assert s.change("N1").status == "proposed" and s.change("N1").origin == "claude"
    assert s.thread("c:N1").messages[0].author == "claude"
    env.service.wait_idle(env.key)
    assert len(env.builder.calls) == 1


def test_propose_before_a_named_change(env):
    assert post(env, "/changes", change=NEW_CHANGE, before="A2").status_code == 200
    assert [c.id for c in saved(env).changes] == ["A1", "N1", "A2", "A3", "A4"]
    other = dict(NEW_CHANGE, id="N2", edits=[{"old": "Paragraph four continues", "new": "Paragraph four goes on"}])
    assert post(env, "/changes", change=other, after="A3").status_code == 200
    assert [c.id for c in saved(env).changes] == ["A1", "N1", "A2", "A3", "N2", "A4"]


def test_propose_refuses_duplicates_and_edits_that_do_not_match(env):
    assert post(env, "/changes", change=dict(NEW_CHANGE, id="A1")).status_code == 409
    assert post(env, "/changes", change=dict(NEW_CHANGE, edits=[{"old": "not there", "new": "x"}])).status_code == 409
    assert post(env, "/changes", change=NEW_CHANGE, before="nope").status_code == 404
    assert [c.id for c in saved(env).changes] == ["A1", "A2", "A3", "A4"]


def test_export_lists_changes_statuses_and_threads(env, monkeypatch):
    env.service.comment(env.key, "A1", "Why this wording?")
    env.service.reply(env.key, "c:A1", "Because it is exact.")
    env.client.post(f"/api/reviews/{env.key}/changes/A2/decision", json={"status": "rejected"})
    monkeypatch.setattr(cli, "probe", lambda port: False)
    out = CliRunner().invoke(cli.main, ["export", env.key]).output
    assert out.startswith("# Mini review")
    for needle in ("A1", "A2", "A3", "A4", "rejected", "Why this wording?", "Because it is exact.", "Paragraph five"):
        assert needle in out, needle


def test_cli_reply_revise_and_propose_go_through_the_server(env, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(cli, "running_port", lambda: 18700)
    monkeypatch.setattr(cli, "_api", lambda port, method, path, **kw: calls.append((method, path, kw.get("json"))) or {"ok": True, "id": "c:A1", "version": 2})
    run = lambda *a: CliRunner().invoke(cli.main, [str(x) for x in a], catch_exceptions=False)
    reply = tmp_path / "reply.md"
    reply.write_text("Because $a_s$.\n")
    assert run("reply", env.key, "c:A1", "--answers", "m1", "--file", reply, "--resolve").exit_code == 0
    assert run("reply", env.key, "c:A1", "--answers", "m1", "--text", "short").exit_code == 0
    edits = tmp_path / "edits.json"
    edits.write_text(json.dumps({"edits": NEW_A1, "why": "from the file"}))
    assert run("revise", env.key, "A1", "--file", edits, "--note", "done").exit_code == 0
    change = tmp_path / "change.json"
    change.write_text(json.dumps(NEW_CHANGE))
    assert run("propose", env.key, "--file", change, "--after", "A2", "--note", "new").exit_code == 0
    assert calls == [
        ("POST", f"/api/reviews/{env.key}/threads/c:A1/messages", {"author": "claude", "text": "Because $a_s$.", "resolve": True, "answers": "m1"}),
        ("POST", f"/api/reviews/{env.key}/threads/c:A1/messages", {"author": "claude", "text": "short", "resolve": False, "answers": "m1"}),
        ("POST", f"/api/reviews/{env.key}/changes/A1/revise", {"edits": NEW_A1, "why": "from the file", "note": "done", "answers": None}),
        ("POST", f"/api/reviews/{env.key}/changes", {"change": NEW_CHANGE, "before": None, "after": "A2", "note": "new"}),
    ]
    assert run("reply", env.key, "c:A1", "--answers", "m1").exit_code != 0  # needs --file or --text
