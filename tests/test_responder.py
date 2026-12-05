import json
import threading
import time

import pytest

from redline import appconfig, store as store_mod
from redline.build import BuildState, save_state
from redline.responder import SCHEMA, TOOLS, AutoAnswer, RunResult, build_command, prompt_for
from redline.service import Service
from redline.store import ReviewStore

from test_server import StubBuilder


def wait_until(check, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


class FakeClaude:
    """Stands in for the Claude command. Like the real run, it cannot act: it only returns answers as data."""

    def __init__(self, service, key):
        self.service, self.key = service, key
        self.runs = []
        self.gate = threading.Event()
        self.gate.set()
        self.answer = self.reply_to_everything
        self.ok = True

    def reply_to_everything(self):
        replies = []
        for item in self.service.pending(self.key):
            if item["kind"] == "comment":
                last = [m for m in item["thread"]["messages"] if m["author"] == "user" and not m.get("note")][-1]["id"]
                replies.append({"thread": item["thread"]["id"], "answers": last, "text": "an automatic answer"})
        return {"replies": replies}

    def __call__(self, command, cwd, prompt):
        self.runs.append({"command": command, "cwd": str(cwd), "prompt": prompt})
        self.gate.wait(5)
        if not self.ok:
            return RunResult(False, "something went wrong", None, {"is_error": True})
        return RunResult(True, "done", self.answer(), {})


@pytest.fixture
def env(mini_store, redline_home):
    key = store_mod.register(mini_store.folder)
    save_state(mini_store, BuildState("ok", "old", {}))
    service = Service(builder=StubBuilder(), listening_grace=0.2)
    fake = FakeClaude(service, key)
    auto = AutoAnswer(service, runner=fake, delay=0.05, poll=0.02)
    service.auto = auto
    appconfig.set_auto_answer(True)
    auto.start()
    yield type("Env", (), dict(key=key, service=service, fake=fake, auto=auto, store=mini_store))
    auto.stop()


def thread(env, tid):
    return env.service.store(env.key).thread(tid)


# ---- what the run is allowed ----------------------------------------------------------

def test_the_run_has_three_read_only_tools_and_inherits_nothing():
    """Review finding C1: nothing on the machine or in the paper's folder may widen the run."""
    command = build_command(appconfig.AppConfig(claude=["claude"], model="sonnet", budget=1.5), "1111-2222", resume=False)
    assert command[:2] == ["claude", "-p"]
    assert "--restricted" in command and "--disable-slash-commands" in command and "--strict-mcp-config" in command
    assert command[command.index("--tools") + 1] == TOOLS == "Read,Grep,Glob"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--max-budget-usd") + 1] == "1.5"
    assert json.loads(command[command.index("--json-schema") + 1]) == SCHEMA
    assert command[command.index("--session-id") + 1] == "1111-2222" and command[command.index("--model") + 1] == "sonnet"
    joined = " ".join(c for c in command if not c.startswith("{"))
    for forbidden in ("Bash", "Skill", "Edit", "Write", "WebFetch", "--allowedTools", "--add-dir", "dangerously", "bypassPermissions", "acceptEdits", "mcp"):
        assert forbidden not in joined.replace("--strict-mcp-config", ""), forbidden
    resumed = build_command(appconfig.AppConfig(), "abc", resume=True)
    assert resumed[resumed.index("--resume") + 1] == "abc" and "--session-id" not in resumed and "--model" not in resumed


def test_the_answer_format_has_no_way_to_apply_approve_withdraw_or_delete():
    assert set(SCHEMA["properties"]) == {"replies", "revisions", "proposals"}
    text = json.dumps(SCHEMA)
    for word in ("apply", "approve", "status", "withdraw", "delete", "decision"):
        assert word not in text, word


def test_the_prompt_goes_in_on_standard_input_and_the_run_is_marked(monkeypatch, tmp_path):
    from redline import responder

    seen = {}

    def fake_run(command, **kwargs):
        seen["command"], seen["kwargs"] = command, kwargs
        return type("P", (), {"stdout": json.dumps({"result": "ok", "is_error": False, "structured_output": {"replies": []}}), "stderr": "", "returncode": 0})()

    monkeypatch.setattr(responder.subprocess, "run", fake_run)
    result = responder.run_claude(["claude", "-p"], tmp_path, "THE PROMPT")
    assert result.ok and result.structured == {"replies": []}
    assert seen["kwargs"]["input"] == "THE PROMPT" and "THE PROMPT" not in seen["command"]
    assert seen["kwargs"]["env"]["REDLINE_UNATTENDED"] == "1" and seen["kwargs"]["cwd"] == tmp_path


def test_a_run_that_times_out_says_so_briefly(monkeypatch, tmp_path):
    from redline import responder

    def slow(command, **kwargs):
        raise responder.subprocess.TimeoutExpired(command, 900)

    monkeypatch.setattr(responder.subprocess, "run", slow)
    result = responder.run_claude(["claude", "-p"], tmp_path, "A VERY LONG PROMPT")
    assert not result.ok and "15 minutes" in result.text and "PROMPT" not in result.text


def test_the_prompt_tells_the_run_what_it_is_and_gives_it_what_it_needs(env):
    env.auto.stop()
    env.service.comment(env.key, "A1", "Could this be shorter?")
    items = env.service.pending(env.key)
    text = prompt_for(env.key, items, {"proposed": ".redline/r1/claude/proposed.tex", "at:A1": ".redline/r1/claude/at-A1.tex"}, ["the revision of A1 was refused: found 0"])
    for needle in ("unattended", "cannot run commands", "only the user", "thread id: c:A1", "answer to: m1", "Could this be shorter?",
                   ".redline/r1/claude/proposed.tex", ".redline/r1/claude/at-A1.tex", "previous attempt was not posted", "found 0"):
        assert needle in text, needle
    assert "redline reply" not in text and "--file" not in text  # no commands: it has no shell to run them in


# ---- answering -----------------------------------------------------------------------

def test_a_comment_with_nobody_listening_is_answered(env):
    env.service.comment(env.key, "A1", "Why this wording?")
    assert wait_until(lambda: env.service.pending(env.key) == [])
    assert len(env.fake.runs) == 1
    run = env.fake.runs[0]
    assert run["cwd"] == str(env.store.project_dir)
    assert "Why this wording?" in run["prompt"]
    t = thread(env, "c:A1")
    assert t.messages[-1].author == "claude" and t.messages[-1].text == "an automatic answer" and t.waiting == "user"
    state = env.service.claude(env.key)
    assert state["auto"] is True and state["answering"] is False and state["error"] is None and state["stuck"] == []
    assert "Why this wording?" in (env.store.folder / "claude.log").read_text()
    files = env.store.folder / "claude"
    assert (files / "proposed.tex").exists() and (files / "at-A1.tex").exists()
    assert "holds pathwise" not in (files / "at-A1.tex").read_text() and "path-by-path" in (files / "proposed.tex").read_text()


def test_answering_is_reported_while_a_run_is_under_way(env):
    env.fake.gate.clear()
    env.service.comment(env.key, "A1", "q")
    assert wait_until(lambda: env.service.claude(env.key)["answering"])
    env.fake.gate.set()
    assert wait_until(lambda: not env.service.claude(env.key)["answering"])
    assert len(env.fake.runs) == 1


def test_not_started_while_a_session_is_listening(env):
    waiter = threading.Thread(target=lambda: env.service.wait(env.key, set(), timeout=0.6))
    waiter.start()
    time.sleep(0.1)
    env.service.comment(env.key, "A1", "q")
    waiter.join()
    time.sleep(0.1)                    # still inside the grace period
    assert env.fake.runs == []
    assert wait_until(lambda: len(env.fake.runs) == 1)   # nobody answered and the session is gone: Redline steps in


def test_not_started_when_the_switch_is_off(env):
    appconfig.set_auto_answer(False)
    env.service.comment(env.key, "A1", "q")
    time.sleep(0.4)
    assert env.fake.runs == [] and env.service.claude(env.key)["auto"] is False


def test_only_a_comment_starts_a_run(env):
    """Review finding I3: a change in conflict or a failed build costs nothing until the user asks something."""
    env.service.store(env.key).change("A4").conflict = "edit 1: found 0, expected 1"
    assert [i["kind"] for i in env.service.pending(env.key)] == ["conflict"]
    time.sleep(0.4)
    assert env.fake.runs == []


def test_the_second_run_continues_the_same_conversation(env):
    env.service.comment(env.key, "A1", "first")
    assert wait_until(lambda: env.service.pending(env.key) == [])
    env.service.comment(env.key, "A2", "second")
    assert wait_until(lambda: len(env.fake.runs) == 2 and env.service.pending(env.key) == [])
    first, second = env.fake.runs[0]["command"], env.fake.runs[1]["command"]
    session = first[first.index("--session-id") + 1]
    assert second[second.index("--resume") + 1] == session and "--session-id" not in second
    assert json.loads((env.store.folder / "claude.json").read_text())["session"] == session


# ---- carrying out what the run returned ----------------------------------------------

def test_a_reply_for_a_thread_it_was_not_asked_about_is_ignored(env):
    env.service.comment(env.key, "A2", "an earlier thread")
    assert wait_until(lambda: env.service.pending(env.key) == [])
    before = len(thread(env, "c:A2").messages)
    env.fake.answer = lambda: {"replies": [{"thread": "c:A2", "answers": "m1", "text": "uninvited"}, {"thread": "c:A1", "answers": "m1", "text": "invited"}]}
    env.service.comment(env.key, "A1", "q")
    assert wait_until(lambda: env.service.pending(env.key) == [])
    assert len(thread(env, "c:A2").messages) == before
    assert thread(env, "c:A1").messages[-1].text == "invited"


def test_a_revision_is_made_only_for_the_change_under_discussion(env):
    good = [{"old": "its representation holds almost surely.", "new": "its representation holds on every path."}]
    env.fake.answer = lambda: {"replies": [{"thread": "c:A1", "answers": "m1", "text": "Revised."}],
                               "revisions": [{"change": "A1", "edits": good, "note": "Shorter."}]}
    env.service.comment(env.key, "A1", "make it shorter")
    assert wait_until(lambda: env.service.pending(env.key) == [])
    s = env.service.store(env.key)
    assert s.change("A1").version == 2 and s.change("A1").edits[0].new.endswith("on every path.")
    assert [m.text for m in s.thread("c:A1").messages][-2:] == ["Shorter.", "Revised."]

    # a revision of some other change is refused, nothing is posted, and the next attempt is told why
    env.fake.answer = lambda: {"replies": [{"thread": "c:A2", "answers": "m1", "text": "Done."}],
                               "revisions": [{"change": "A3", "edits": [{"old": "x", "new": "y"}]}]}
    env.service.comment(env.key, "A2", "another")
    assert wait_until(lambda: len(env.fake.runs) >= 3)
    assert s.change("A3").version == 1
    assert "none of these comments is on that change" in env.fake.runs[2]["prompt"]


def test_edits_that_do_not_match_are_not_posted_and_the_comment_stays_owed(env):
    env.fake.answer = lambda: {"replies": [{"thread": "c:A1", "answers": "m1", "text": "Revised."}],
                               "revisions": [{"change": "A1", "edits": [{"old": "text that is not there", "new": "x"}]}]}
    env.service.comment(env.key, "A1", "change it")
    assert wait_until(lambda: env.service.claude(env.key)["stuck"] == ["c:A1"])
    assert len(env.fake.runs) == 2
    assert [m.author for m in thread(env, "c:A1").messages] == ["user"]         # no false "Revised."
    assert env.service.store(env.key).change("A1").version == 1
    assert "found 0" in env.fake.runs[1]["prompt"]


def test_a_proposal_is_added_for_the_user_to_decide(env):
    env.fake.answer = lambda: {"replies": [{"thread": "c:A2", "answers": "m1", "text": "Proposed as N1."}],
                               "proposals": [{"id": "N1", "where": "Paragraph two", "why": "Shorter.", "note": "As you asked.",
                                              "edits": [{"old": "which exist for every positive time", "new": "which exist for all $t>0$"}]}]}
    env.service.comment(env.key, "A2", "also shorten paragraph two")
    assert wait_until(lambda: env.service.pending(env.key) == [])
    s = env.service.store(env.key)
    assert [c.id for c in s.changes][-1] == "N1" and s.change("N1").status == "proposed"
    assert s.thread("c:N1").messages[0].text == "As you asked."


# ---- giving up, and staying given up -------------------------------------------------

def test_gives_up_after_two_runs_and_keeps_saying_so(env):
    """Review finding I2: the notice lasts until the comment is answered, across later runs and a restart."""
    env.fake.answer = lambda: {"replies": []}
    env.service.comment(env.key, "A1", "unanswerable")
    assert wait_until(lambda: env.service.claude(env.key)["stuck"] == ["c:A1"])
    time.sleep(0.3)
    assert len(env.fake.runs) == 2
    assert "c:A1" in env.service.claude(env.key)["error"]
    assert len(env.service.pending(env.key)) == 1

    env.fake.answer = env.fake.reply_to_everything        # another thread is answered; the first stays given up
    env.fake.answer = lambda: {"replies": [{"thread": "c:A2", "answers": "m1", "text": "fine"}]}
    env.service.comment(env.key, "A2", "a new one")
    assert wait_until(lambda: thread(env, "c:A2").waiting == "user")
    assert env.service.claude(env.key)["stuck"] == ["c:A1"]

    env.auto.stop()                                        # a restart does not try it again
    again = AutoAnswer(env.service, runner=env.fake, delay=0.05, poll=0.02)
    env.service.auto = again
    again.start()
    runs = len(env.fake.runs)
    time.sleep(0.4)
    again.stop()
    assert len(env.fake.runs) == runs and again.state(env.key)["stuck"] == ["c:A1"]

    env.service.reply(env.key, "c:A1", "a session answered it", answers="m1")
    assert again.state(env.key)["stuck"] == [] and again.state(env.key)["error"] is None


def test_a_failing_or_crashing_run_does_not_stop_the_service(env):
    env.fake.ok = False
    env.service.comment(env.key, "A1", "q")
    assert wait_until(lambda: env.service.claude(env.key)["stuck"] == ["c:A1"])
    assert "something went wrong" in env.service.claude(env.key)["error"]

    def boom(command, cwd, prompt):
        raise OSError("claude: command not found")

    env.auto.runner = boom
    env.service.comment(env.key, "A2", "q")
    assert wait_until(lambda: "c:A2" in env.service.claude(env.key)["stuck"])
    assert env.service.decide(env.key, "A3", "approved")["status"] == "approved"


def test_one_unreadable_review_does_not_stop_answers_for_the_others(env, tmp_path, mini_changes):
    """Review finding I4."""
    other = tmp_path / "broken" / "paper dir"
    other.mkdir(parents=True)
    (other / "mini.tex").write_text("x\n")
    bad = ReviewStore.create(other / "mini.tex", "aaa", "Broken", mini_changes, None)
    store_mod.register(bad.folder)
    (bad.folder / "changes.json").write_text("{ not json")
    env.service.comment(env.key, "A1", "still answered?")
    assert wait_until(lambda: env.service.pending(env.key) == [])
