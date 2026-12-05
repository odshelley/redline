import json
import os

import pytest
from click.testing import CliRunner

from redline import cli, store as store_mod
from redline.store import ReviewStore

from conftest import FIXTURES, MINI_SCOPE


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(cli, "probe", lambda port: False)  # no server unless a test says so
    runner = CliRunner()

    def invoke(*args):
        result = runner.invoke(cli.main, [str(a) for a in args], catch_exceptions=False)
        return result

    return invoke


def new_mini(run, mini_project, *extra):
    return run(
        "new", mini_project, "--changes", FIXTURES / "mini" / "mini_changes.json", "--id", "r1", "--title", "Mini review",
        "--scope-start", MINI_SCOPE.start, "--scope-end", MINI_SCOPE.end, "--no-open", *extra,
    )


def test_new_creates_registers_and_prints_the_key(run, mini_project):
    result = new_mini(run, mini_project)
    assert result.exit_code == 0, result.output
    key = result.output.strip().splitlines()[-1]
    assert key == "paper-dir--r1"
    folder = mini_project.parent / ".redline" / "r1"
    assert store_mod.registry() == {key: str(folder.resolve())}
    s = ReviewStore(folder)
    assert len(s.changes) == 4 and s.review.scope == MINI_SCOPE and s.review.title == "Mini review"


def test_new_without_changes_makes_a_reading_review_with_a_dated_id(run, mini_project):
    result = run("new", mini_project, "--title", "Just reading", "--no-open")
    assert result.exit_code == 0, result.output
    key = result.output.strip().splitlines()[-1]
    folder = store_mod.registry()[key]
    assert os.path.basename(folder).endswith("-just-reading") and os.path.basename(folder)[:4].isdigit()
    assert ReviewStore(folder).changes == []


def test_new_refuses_a_bad_scope(run, mini_project):
    result = run("new", mini_project, "--id", "bad", "--scope-start", "[nope]", "--scope-end", "[nope2]", "--no-open")
    assert result.exit_code != 0 and "scope" in result.output.lower()
    assert not (mini_project.parent / ".redline" / "bad").exists()


def test_list_and_status(run, mini_project):
    new_mini(run, mini_project)
    assert "paper-dir--r1" in run("list").output and "Mini review" in run("list").output
    out = run("status", "paper-dir--r1").output
    assert "proposed 4" in out and "approved 0" in out


def test_unknown_review_is_an_error(run):
    result = run("status", "nope")
    assert result.exit_code != 0 and "nope" in result.output


def test_text_at_a_change_stops_before_it(run, mini_project):
    new_mini(run, mini_project)
    before_a4 = run("text", "paper-dir--r1", "--at", "A4").output
    assert "holds pathwise." in before_a4 and "path-by-path" not in before_a4
    everything = run("text", "paper-dir--r1").output
    assert "holds path-by-path." in everything and "Paragraph five" not in everything


@pytest.mark.latex
def test_apply_yes_applies_the_approved_changes(run, mini_project):
    new_mini(run, mini_project)
    s = ReviewStore(mini_project.parent / ".redline" / "r1")
    s.change("A1").status = "approved"
    s.change("A4").status = "approved"
    s.change("A4").edits[0].old = "no such text"
    s.save()
    result = run("apply", "paper-dir--r1", "--yes")
    assert result.exit_code == 0, result.output
    assert "A1" in result.output and "A4" in result.output and "held back" in result.output
    assert "holds pathwise." in mini_project.read_text()
    assert ReviewStore(s.folder).change("A1").status == "applied"


def test_apply_with_nothing_approved_says_so(run, mini_project):
    new_mini(run, mini_project)
    result = run("apply", "paper-dir--r1", "--yes")
    assert "nothing" in result.output.lower()


def test_open_reuses_a_running_server(run, mini_project, monkeypatch, redline_home):
    new_mini(run, mini_project)
    redline_home.mkdir(exist_ok=True)
    (redline_home / "server.json").write_text(json.dumps({"pid": os.getpid(), "port": 18799}))
    monkeypatch.setattr(cli, "probe", lambda port: port == 18799)
    monkeypatch.setattr(cli, "start_server", lambda port: pytest.fail("must not start a second server"))
    opened = []
    monkeypatch.setattr(cli, "launch", opened.append)
    result = run("open", "paper-dir--r1")
    assert result.exit_code == 0, result.output
    assert opened == ["http://127.0.0.1:18799/#/review/paper-dir--r1"]


def test_open_starts_a_server_when_none_answers(run, mini_project, monkeypatch):
    new_mini(run, mini_project)
    started, opened = [], []
    monkeypatch.setattr(cli, "start_server", lambda port: started.append(port) or port)
    monkeypatch.setattr(cli, "launch", opened.append)
    result = run("open")
    assert result.exit_code == 0, result.output
    assert started == [18700] and opened == ["http://127.0.0.1:18700/#/"]


def free_port():
    import socket

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_serve_refuses_while_another_server_holds_the_lock(run):
    """Review finding I4: there is never a second writer."""
    with store_mod.server_lock():
        result = run("serve", "--port", free_port())
    assert result.exit_code != 0 and "already running" in result.output


def test_direct_build_refuses_while_a_server_holds_the_lock(run, mini_project):
    new_mini(run, mini_project)
    with store_mod.server_lock():
        result = run("build", "paper-dir--r1")
    assert result.exit_code != 0 and "running" in result.output


def test_stop_ends_a_server_that_has_a_page_open(run, redline_home):
    """Review finding I4: an open event stream must not keep the old server alive."""
    import subprocess
    import sys
    import threading
    import time

    import httpx

    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "redline.cli", "serve", "--port", str(port)], env={**os.environ, "REDLINE_HOME": str(redline_home)})
    try:
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/api/reviews", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            pytest.fail("server did not start")
        assert json.loads((redline_home / "server.json").read_text())["port"] == port

        def hold_stream():
            try:
                with httpx.stream("GET", f"http://127.0.0.1:{port}/api/events", timeout=None) as r:
                    for _ in r.iter_lines():
                        pass
            except httpx.HTTPError:
                pass

        threading.Thread(target=hold_stream, daemon=True).start()
        time.sleep(0.5)
        started = time.time()
        result = run("stop")
        assert "stopped" in result.output
        assert proc.poll() is not None, "the server is still alive after stop returned"
        assert time.time() - started < 10
        assert not (redline_home / "server.json").exists()
        assert "no server running" in run("stop").output
    finally:
        if proc.poll() is None:
            proc.kill()


def test_port_can_be_set_through_the_environment(run, mini_project, monkeypatch):
    new_mini(run, mini_project)
    monkeypatch.setenv("REDLINE_PORT", "19999")
    started, opened = [], []
    monkeypatch.setattr(cli, "start_server", lambda port: started.append(port) or port)
    monkeypatch.setattr(cli, "launch", opened.append)
    assert run("open").exit_code == 0
    assert started == [19999] and opened == ["http://127.0.0.1:19999/#/"]


def test_an_unattended_run_cannot_apply_or_manage_the_app(run, mini_project, monkeypatch):
    """A Claude run that Redline started itself must never write to the paper."""
    new_mini(run, mini_project)
    s = ReviewStore(mini_project.parent / ".redline" / "r1")
    s.change("A1").status = "approved"
    s.save()
    before = mini_project.read_bytes()
    monkeypatch.setenv("REDLINE_UNATTENDED", "1")
    for args in (("apply", "paper-dir--r1", "--yes"), ("stop",), ("forget", "paper-dir--r1"), ("serve",), ("new", mini_project, "--no-open"), ("build", "paper-dir--r1"), ("open",),
                 ("withdraw", "paper-dir--r1", "A1"), ("reply", "paper-dir--r1", "c:A1", "--answers", "m1", "--text", "x"), ("wait", "paper-dir--r1")):
        result = run(*args)
        assert result.exit_code != 0 and "unattended" in result.output, args
    assert mini_project.read_bytes() == before
    assert ReviewStore(s.folder).change("A1").status == "approved"
    assert run("status", "paper-dir--r1").exit_code == 0   # reading is fine
    assert run("text", "paper-dir--r1").exit_code == 0
