"""Browser tests against a real server and real LaTeX builds of the mini paper."""
import shutil
import socket
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import expect

from redline import store as store_mod
from redline.importer import load_changes
from redline.model import Change, Edit
from redline.server import create_app
from redline.service import Service
from redline.store import ReviewStore

from conftest import FIXTURES, MINI_SCOPE

pytestmark = [pytest.mark.e2e, pytest.mark.latex]


class LiveServer:
    """A real server on a fixed port that a test can stop and start again."""

    def __init__(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.url = f"http://127.0.0.1:{self.port}"
        self.srv = None
        self.thread = None

    def start(self):
        self.service = Service()
        self.srv = uvicorn.Server(uvicorn.Config(create_app(self.service), host="127.0.0.1", port=self.port, log_level="warning", timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.srv.run, daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.srv.started:
                return
            time.sleep(0.05)
        raise RuntimeError("server did not start")

    def stop(self):
        if self.srv:
            self.srv.should_exit = True
            self.thread.join(10)
            self.srv = None


@pytest.fixture
def server():
    live = LiveServer()
    live.start()
    yield live
    live.stop()


def make_review(tmp_path, name="r1", extra=()):
    project = tmp_path / name / "paper dir"
    project.mkdir(parents=True)
    for f in ("mini.tex", "mini_macros.tex"):
        shutil.copy(FIXTURES / "mini" / f, project / f)
    changes = load_changes(FIXTURES / "mini" / "mini_changes.json") + list(extra)
    store = ReviewStore.create(project / "mini.tex", name, f"Mini {name}", changes, MINI_SCOPE)
    return store, store_mod.register(store.folder)


def open_review(page, server, key):
    page.goto(f"{server.url}/#/review/{key}")
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=60_000)


def region(page, cid):
    return page.locator(f".pdfview.active .region[data-change={cid}]").first


def item(page, cid):
    return page.locator(f"[data-testid=change-item][data-change={cid}]")


def test_review_decide_reload_switch_and_reject(page, server, tmp_path):
    requests = []
    page.on("request", lambda r: requests.append(r.url))
    store, key = make_review(tmp_path)
    open_review(page, server, key)

    expect(page.locator("[data-testid=change-item]")).to_have_count(4)
    assert page.locator(".pdfview.active .region").count() >= 4
    expect(page.locator(".pdfview.active canvas").first).to_be_visible()

    region(page, "A1").locator(".badge").click()
    expect(item(page, "A1")).to_have_class(__import__("re").compile(r"\bselected\b"))
    expect(item(page, "A1")).to_contain_text("Almost surely")

    item(page, "A1").locator("[data-action=approve]").click()
    expect(region(page, "A1")).to_have_attribute("data-status", "approved")
    expect(page.locator("[data-testid=progress]")).to_have_text("1 of 4 decided")
    assert ReviewStore(store.folder).change("A1").status == "approved"

    page.reload()
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=30_000)
    expect(region(page, "A1")).to_have_attribute("data-status", "approved")
    expect(page.locator("[data-testid=progress]")).to_have_text("1 of 4 decided")

    item(page, "A3").click()
    expect(item(page, "A3")).to_contain_text("as in the Lévy case of Schrödinger.")
    page.keyboard.press("3")
    expect(page.locator(".pdfview.active")).to_have_attribute("data-view", "proposed")
    expect(region(page, "A3")).to_be_in_viewport()

    item(page, "A2").click()
    page.keyboard.press("r")
    expect(item(page, "A2")).to_have_attribute("data-status", "rejected")
    expect(page.locator(".pdfview.active .region[data-change=A2]")).to_have_count(0, timeout=60_000)
    expect(region(page, "A3")).to_be_visible()

    page.keyboard.press("u")
    expect(item(page, "A2")).to_have_attribute("data-status", "proposed")
    expect(page.locator(".pdfview.active .region[data-change=A2]")).not_to_have_count(0, timeout=60_000)

    assert all(u.startswith(server.url) or u.startswith("blob:") or u.startswith("data:") for u in requests), [u for u in requests if not u.startswith(server.url)]


def test_apply_from_the_dialog_changes_the_file(page, server, tmp_path):
    store, key = make_review(tmp_path)
    store.change("A1").status = "approved"
    store.change("A4").status = "approved"
    store.change("A4").edits[0].old = "no such text"
    store.save()
    open_review(page, server, key)

    page.locator("[data-testid=apply]").click()
    dialog = page.locator("[data-testid=apply-dialog]")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("A1")
    expect(dialog.locator("[data-testid=blocked]")).to_contain_text("A4")
    dialog.locator("[data-testid=apply-confirm]").click()
    expect(dialog.locator("[data-testid=apply-result]")).to_contain_text("backup", timeout=60_000)
    assert "holds pathwise." in store.main.read_text()
    dialog.locator("[data-testid=apply-close]").click()
    expect(item(page, "A1")).to_have_attribute("data-status", "applied")
    expect(page.locator(".pdfview.active .region[data-change=A2]").first).to_be_visible(timeout=60_000)
    expect(page.locator(".pdfview.active .region[data-change=A1]")).to_have_count(0)


def test_proposed_text_that_does_not_compile_shows_the_error_and_the_original(page, server, tmp_path):
    bad = Change("B1", "fix", "Paragraph two", "Breaks the build.", [Edit("Paragraph two recalls", r"\undefinedmacro Paragraph two recalls")])
    store, key = make_review(tmp_path, "broken", extra=[bad])
    page.goto(f"{server.url}/#/review/{key}")
    banner = page.locator("[data-testid=build-error]")
    expect(banner).to_be_visible(timeout=60_000)
    expect(banner).to_contain_text("Undefined control sequence")
    expect(page.locator("[data-testid=change-item]")).to_have_count(5)
    page.keyboard.press("1")
    expect(page.locator(".pdfview.active")).to_have_attribute("data-view", "original")
    expect(page.locator(".pdfview.active canvas").first).to_be_visible(timeout=30_000)


def test_home_lists_reviews_and_drift_offers_rebase(page, server, tmp_path):
    store, key = make_review(tmp_path)
    page.goto(f"{server.url}/#/")
    card = page.locator(f"[data-testid=review-card][data-key={key}]")
    expect(card).to_contain_text("Mini r1")
    expect(card).to_contain_text("4 undecided")
    card.click()
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=60_000)
    store.main.write_text(store.main.read_text() + "% edited outside\n")
    page.reload()
    drift = page.locator("[data-testid=drift]")
    expect(drift).to_be_visible(timeout=30_000)
    drift.locator("button").click()
    expect(drift).to_be_hidden(timeout=60_000)


def test_a_decision_that_cannot_be_saved_is_not_shown_as_made(page, server, tmp_path):
    """Review finding I2."""
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A1").click()
    server.stop()
    page.keyboard.press("a")
    offline = page.locator("[data-testid=offline]")
    expect(offline).to_be_visible(timeout=15_000)
    expect(item(page, "A1")).to_have_attribute("data-status", "proposed")
    expect(page.locator("[data-testid=progress]")).to_have_text("0 of 4 decided")
    assert ReviewStore(store.folder).change("A1").status == "proposed"

    saved = ReviewStore(store.folder)
    saved.change("A2").status = "approved"
    saved.save()
    server.start()
    expect(item(page, "A2")).to_have_attribute("data-status", "approved", timeout=30_000)
    expect(offline).to_be_hidden()
    page.keyboard.press("a")
    expect(item(page, "A1")).to_have_attribute("data-status", "approved")
    assert ReviewStore(store.folder).change("A1").status == "approved"


def test_kind_filter_arrow_keys_and_rebuild(page, server, tmp_path):
    """Review findings M5 and I3, and the ruling that arrow keys scroll."""
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    page.locator("[data-filter-kind=fix]").click()
    expect(page.locator("[data-testid=change-item]")).to_have_count(2)
    expect(item(page, "A1")).to_be_visible()
    expect(item(page, "A4")).to_be_visible()
    page.locator("[data-filter-kind=all]").click()
    expect(page.locator("[data-testid=change-item]")).to_have_count(4)

    page.keyboard.press("ArrowDown")
    expect(page.locator("[data-testid=change-item].selected")).to_have_count(0)
    page.keyboard.press("j")
    expect(item(page, "A1")).to_have_class(__import__("re").compile(r"\bselected\b"))

    with page.expect_response(lambda r: r.url.endswith("/build") and r.request.method == "POST") as info:
        page.locator("[data-testid=rebuild]").click()
    assert info.value.status == 202
