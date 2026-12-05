"""Browser tests: papers on the home screen, and comments answered with no session open."""
import shutil
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import expect

from redline import appconfig, store as store_mod
from redline.responder import AutoAnswer, RunResult
from redline.server import create_app
from redline.service import Service
from redline.store import ReviewStore

from conftest import FIXTURES
from test_passages_flow import drag_over, span
from test_review_flow import LiveServer

pytestmark = [pytest.mark.e2e, pytest.mark.latex]


class AnsweringServer(LiveServer):
    """A live server whose automatic answers come from a stand-in for the Claude command."""

    def start(self):
        self.service = Service()
        self.runs = []
        self.gate = threading.Event()
        self.gate.set()

        self.answers = True

        def fake_claude(command, cwd, prompt):
            self.runs.append(command)
            self.gate.wait(10)
            replies = []
            if self.answers:
                for key in self.service.keys():
                    for item in self.service.pending(key):
                        if item["kind"] == "comment":
                            last = [m for m in item["thread"]["messages"] if m["author"] == "user" and not m.get("note")][-1]["id"]
                            replies.append({"thread": item["thread"]["id"], "answers": last, "text": "An automatic answer with $a_s$."})
            return RunResult(True, "done", {"replies": replies}, {})

        self.service.auto = AutoAnswer(self.service, runner=fake_claude, delay=0.3, poll=0.1)
        self.service.auto.start()
        self.srv = uvicorn.Server(uvicorn.Config(create_app(self.service), host="127.0.0.1", port=self.port, log_level="warning", timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.srv.run, daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.srv.started:
                return
            time.sleep(0.05)
        raise RuntimeError("server did not start")

    def stop(self):
        self.service.auto.stop()
        super().stop()


@pytest.fixture
def projects_root(tmp_path, redline_home):
    root = tmp_path / "Projects"
    for project, name in (("bridges", "paper.tex"), ("other-work", "notes.tex")):
        folder = root / project
        folder.mkdir(parents=True)
        shutil.copy(FIXTURES / "mini" / "mini.tex", folder / name)
        shutil.copy(FIXTURES / "mini" / "mini_macros.tex", folder / "mini_macros.tex")
    redline_home.mkdir(parents=True, exist_ok=True)
    (redline_home / "config.toml").write_text(f'roots = ["{root}"]\nauto_answer = true\n')
    return root


@pytest.fixture
def server(projects_root):
    live = AnsweringServer()
    live.start()
    yield live
    live.stop()


def test_open_a_paper_from_the_home_screen_and_get_an_answer_with_no_session(page, server, projects_root):
    page.goto(f"{server.url}/#/")
    paper = page.locator("[data-testid=paper]", has_text="paper.tex")
    expect(paper).to_be_visible(timeout=15_000)
    expect(page.locator("[data-testid=paper]")).to_have_count(2)
    page.locator("[data-testid=paper-filter]").fill("bridges")
    expect(page.locator("[data-testid=paper]")).to_have_count(1)
    paper.click()

    expect(span(page, "Paragraph two recalls")).to_be_visible(timeout=60_000)   # built and shown, in reading mode
    expect(page.locator("[data-testid=apply]")).to_be_hidden()
    claude = page.locator("[data-testid=claude]")
    expect(claude).to_have_text("Claude: on call")
    assert len(store_mod.registry()) == 1
    assert (projects_root / "bridges" / ".redline").is_dir()

    server.gate.clear()
    drag_over(page, span(page, "Paragraph two recalls"))
    page.locator("[data-testid=passage-comment]").click()
    composer = page.locator("[data-testid=passage-composer]")
    composer.locator("textarea").fill("Why do the densities exist?")
    composer.locator("[data-testid=passage-send]").click()
    entry = page.locator("[data-testid=passage-item][data-thread-id=p1]")
    expect(claude).to_have_text("Claude: answering… · 1 waiting", timeout=10_000)
    expect(entry.locator("[data-testid=thread-note]")).to_contain_text("answering")
    server.gate.set()
    expect(entry.locator(".msg[data-author=claude] .katex")).to_be_visible(timeout=10_000)
    expect(claude).to_have_text("Claude: on call")
    assert len(server.runs) == 1

    # back on the home screen the paper shows its review, and opening it again reuses it
    page.goto(f"{server.url}/#/")
    page.locator("[data-testid=paper]", has_text="paper.tex").click()
    expect(page.locator("[data-testid=passage-item][data-thread-id=p1]")).to_be_visible(timeout=30_000)
    assert len(store_mod.registry()) == 1


def test_the_switch_turns_automatic_answers_off(page, server, projects_root):
    page.goto(f"{server.url}/#/")
    switch = page.locator("[data-testid=auto-switch]")
    expect(switch).to_be_checked()
    switch.uncheck()
    expect(switch).not_to_be_checked()
    assert appconfig.load().auto_answer is False
    page.locator("[data-testid=paper]", has_text="notes.tex").click()
    expect(span(page, "Paragraph two recalls")).to_be_visible(timeout=60_000)
    expect(page.locator("[data-testid=claude]")).to_have_text("Claude: not attached")


def test_a_comment_claude_could_not_answer_says_so_and_a_withdrawn_change_can_be_restored(page, server, projects_root):
    """Review findings I2 and I6 (later review)."""
    import httpx
    from redline.importer import load_changes

    main = projects_root / "bridges" / "paper.tex"
    store = ReviewStore.create(main, "r1", "With changes", load_changes(FIXTURES / "mini" / "mini_changes.json"), None)
    key = store_mod.register(store.folder)
    server.answers = False
    page.goto(f"{server.url}/#/review/{key}")
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=60_000)
    entry = page.locator("[data-testid=change-item][data-change=A1]")
    entry.click()
    entry.locator("[data-testid=comment-box]").fill("something it will not answer")
    entry.locator("[data-testid=comment-send]").click()
    expect(entry.locator("[data-testid=thread-note]")).to_contain_text("could not answer this by itself", timeout=15_000)
    expect(page.locator("[data-testid=claude-error]")).to_contain_text("c:A1")
    assert len(server.runs) == 2
    page.reload()
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=30_000)
    expect(page.locator("[data-testid=claude-error]")).to_contain_text("c:A1")   # it does not quietly go away

    httpx.post(f"{server.url}/api/reviews/{key}/changes/A2/withdraw", json={"note": "taken back"})
    other = page.locator("[data-testid=change-item][data-change=A2]")
    other.click()
    other.locator("[data-action=restore]").click()
    expect(other).to_have_attribute("data-status", "proposed")
    assert ReviewStore(store.folder).change("A2").status == "proposed"
