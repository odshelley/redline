import threading
import time

import pytest
from click.testing import CliRunner

from redline import cli, pending, store as store_mod
from redline.build import BuildState, load_state, save_state
from redline.server import create_app
from redline.service import Service
from redline.store import ReviewStore

from conftest import short
from test_server import StubBuilder, local_client


@pytest.fixture
def env(mini_store):
    key = store_mod.register(mini_store.folder)
    save_state(mini_store, BuildState("ok", "old", {}))
    service = Service(builder=StubBuilder(), listening_grace=0.3)
    return type("Env", (), dict(key=key, service=service, client=local_client(create_app(service)), store=mini_store))


def test_nothing_is_owed_on_a_fresh_review(env):
    assert env.service.pending(env.key) == []
    assert env.client.get(f"/api/reviews/{env.key}/pending").json() == {"items": []}


def test_a_comment_is_owed_until_answered(env):
    env.service.comment(env.key, "A1", "Why not keep the reference to Theorem 1.1?")
    items = env.service.pending(env.key)
    assert [i["kind"] for i in items] == ["comment"]
    item = items[0]
    assert short(item["token"]) == "comment:c:A1:m1" and item["change"]["id"] == "A1"
    text = item["text"]
    assert text.startswith("=== redline:") and text.rstrip().endswith("=== end ===")
    for needle in ("Why not keep the reference to Theorem 1.1?", "c:A1", "Paragraph one", "'Almost surely' is vague", f"redline reply {env.key} c:A1 --answers m1", env.key, "its representation holds almost surely."):
        assert needle in text, needle
    env.service.reply(env.key, "c:A1", "Because.")
    assert env.service.pending(env.key) == []


def test_a_second_comment_gets_a_new_token(env):
    env.service.comment(env.key, "A1", "one")
    env.service.comment(env.key, "A1", "two")
    items = env.service.pending(env.key)
    assert len(items) == 1 and short(items[0]["token"]) == "comment:c:A1:m2"
    assert "one" in items[0]["text"] and "two" in items[0]["text"]


def test_a_conflict_is_owed(env):
    env.store.change("A4").conflict = "edit 1: found 0, expected 1: '(?<!semi)pathwise'"
    items = pending.items(env.store, load_state(env.store), "k")
    assert [i["kind"] for i in items] == ["conflict"]
    assert items[0]["token"].startswith("conflict:A4:")
    assert "found 0, expected 1" in items[0]["text"] and "redline revise k A4" in items[0]["text"] and "redline text k --at A4" in items[0]["text"]


def test_a_failed_build_is_owed(env):
    state = BuildState("failed", "abc123", {}, "The proposed text does not compile.\n! Undefined control sequence.")
    items = pending.items(env.store, state, "k")
    assert [i["kind"] for i in items] == ["build-failed"] and items[0]["token"] == "build:abc123"
    assert "Undefined control sequence" in items[0]["text"]


def test_an_apply_is_reported_only_after_since(env):
    env.store.log({"type": "applied", "changes": ["A1"], "backup": "/tmp/b.tex"})
    state = load_state(env.store)
    assert pending.items(env.store, state, "k") == []
    assert pending.items(env.store, state, "k", since="2999-01-01T00:00:00+00:00") == []
    got = pending.items(env.store, state, "k", since="2000-01-01T00:00:00+00:00")
    assert [i["kind"] for i in got] == ["applied"] and "A1" in got[0]["text"] and "/tmp/b.tex" in got[0]["text"]


def test_wait_blocks_on_known_items_and_wakes_on_a_new_one(env):
    env.service.comment(env.key, "A1", "first")
    known = {i["token"] for i in env.service.pending(env.key)}
    started = time.monotonic()
    assert env.service.wait(env.key, known, timeout=0.3) == []
    assert 0.25 < time.monotonic() - started < 2

    threading.Timer(0.2, lambda: env.service.comment(env.key, "A2", "second")).start()
    started = time.monotonic()
    items = env.service.wait(env.key, known, timeout=5)
    assert time.monotonic() - started < 2
    assert [short(i["token"]) for i in items] == ["comment:c:A2:m1"]


def test_wait_returns_at_once_when_something_is_already_owed(env):
    env.service.comment(env.key, "A1", "first")
    r = env.client.post(f"/api/reviews/{env.key}/wait", json={"known": [], "timeout": 5}).json()
    assert [short(i["token"]) for i in r["items"]] == ["comment:c:A1:m1"]


def test_listening_while_and_just_after_a_wait(env):
    assert env.service.claude(env.key) == {"listening": False, "waiting": 0}
    seen = []
    worker = threading.Thread(target=lambda: env.service.wait(env.key, set(), timeout=0.5))
    worker.start()
    time.sleep(0.15)
    seen.append(env.service.claude(env.key)["listening"])
    worker.join()
    seen.append(env.service.claude(env.key)["listening"])  # inside the grace period
    time.sleep(0.4)
    seen.append(env.service.claude(env.key)["listening"])
    assert seen == [True, True, False]
    env.service.comment(env.key, "A1", "q")
    d = env.client.get(f"/api/reviews/{env.key}").json()
    assert d["claude"] == {"listening": False, "waiting": 1}
    assert env.client.get("/api/reviews").json()[0]["claude"]["waiting"] == 1


def test_a_listener_attaching_tells_the_page(env):
    q = env.service.subscribe()
    env.service.wait(env.key, set(), timeout=0.05)
    assert q.get(timeout=2) == {"type": "review", "key": env.key}


def test_cli_pending_reads_the_folder_directly(env, monkeypatch):
    monkeypatch.setattr(cli, "probe", lambda port: False)
    runner = CliRunner()
    assert "nothing waiting" in runner.invoke(cli.main, ["pending", env.key]).output
    s = ReviewStore(env.store.folder)
    env.service.comment(env.key, "A1", "from the app")
    out = runner.invoke(cli.main, ["pending", env.key]).output
    assert "from the app" in out and "=== end ===" in out


def test_cli_wait_prints_each_item_once_and_survives_a_dropped_request(env, monkeypatch):
    calls = []
    answers = [
        cli.click.ClickException("connection refused"),
        {"items": [{"token": "comment:c:A1:m1", "text": "=== redline: comment ===\nhello\n=== end ==="}]},
    ]

    def fake_api(port, method, path, **kwargs):
        calls.append({**kwargs["json"], "known": list(kwargs["json"]["known"])})  # a copy: the command reuses the list
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(cli, "_api", fake_api)
    monkeypatch.setattr(cli, "running_port", lambda: 18700)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    result = CliRunner().invoke(cli.main, ["wait", env.key, "--once"])
    assert result.exit_code == 0, result.output
    assert result.output.count("hello") == 1
    assert calls[0]["known"] == [] and calls[1]["known"] == [] and "since" in calls[1]


def test_blocks_are_safe_to_follow(env):
    """Review findings I1 and M8: no shell-fragile command, and the two prohibitions restated."""
    env.service.comment(env.key, "A1", "q")
    text = env.service.pending(env.key)[0]["text"]
    assert '--text "' not in text
    assert f"redline reply {env.key} c:A1 --answers m1 --file" in text
    assert "<<'EOF'" in text
    assert "Do not edit" in text and "redline apply" in text
    assert f"redline revise {env.key} A1 --answers m1 --file" in text


def test_comment_on_an_applied_change_points_to_propose(env):
    env.service.store(env.key).change("A1").status = "applied"
    env.service.comment(env.key, "A1", "one more thing")
    text = env.service.pending(env.key)[0]["text"]
    assert "redline propose" in text and "redline revise" not in text


def test_changes_view_fallback_is_reported(env):
    """Review finding M13 (spec 8.4)."""
    from redline.build import ViewState

    state = BuildState("ok", "b1", {"changes": ViewState(False, "proposed/proposed.pdf", "! Missing $ inserted.", "proposed")})
    items = pending.items(env.store, state, "k")
    assert [i["kind"] for i in items] == ["changes-view"] and items[0]["token"] == "changes-view:b1"
    assert "Missing $ inserted" in items[0]["text"]


def test_original_that_does_not_compile_is_not_blamed_on_a_change(env):
    state = BuildState("failed", "b2", {}, "The original does not compile.\n! Undefined control sequence.")
    text = pending.items(env.store, state, "k")[0]["text"]
    assert "redline revise" not in text and "tell" in text.lower()


def test_cli_wait_stops_when_the_review_is_gone_and_says_when_the_server_is_silent(env, monkeypatch):
    """Review finding M6."""
    monkeypatch.setattr(cli, "running_port", lambda: 18700)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    answers = [cli.click.ClickException("connection refused")] * 6 + [cli.click.ClickException('404: {"detail":"not found: x"}')]

    def fake_api(port, method, path, **kwargs):
        raise answers.pop(0)

    monkeypatch.setattr(cli, "_api", fake_api)
    result = CliRunner().invoke(cli.main, ["wait", env.key])
    assert result.exit_code != 0
    assert result.output.count("not answering") == 1
    assert "no longer" in result.output


def test_cli_reply_reads_stdin_untouched_and_needs_answers(env, monkeypatch):
    """Review finding I1."""
    calls = []
    monkeypatch.setattr(cli, "running_port", lambda: 18700)
    monkeypatch.setattr(cli, "_api", lambda port, method, path, **kw: calls.append(kw.get("json")) or {"waiting": "user"})
    body = "Because $a_s^*$ and $X_t$ suffice; see `echo INJECTED` here."
    result = CliRunner().invoke(cli.main, ["reply", env.key, "c:A1", "--answers", "m1", "--file", "-"], input=body + "\n")
    assert result.exit_code == 0, result.output
    assert calls == [{"author": "claude", "text": body, "resolve": False, "answers": "m1"}]
    assert CliRunner().invoke(cli.main, ["reply", env.key, "c:A1", "--file", "-"], input="x").exit_code != 0


def test_cli_reply_says_when_a_newer_comment_is_still_waiting(env, monkeypatch):
    monkeypatch.setattr(cli, "running_port", lambda: 18700)
    monkeypatch.setattr(cli, "_api", lambda port, method, path, **kw: {"waiting": "claude"})
    out = CliRunner().invoke(cli.main, ["reply", env.key, "c:A1", "--answers", "m1", "--text", "x"]).output
    assert "newer comment" in out
