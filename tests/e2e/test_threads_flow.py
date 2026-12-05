"""Browser tests for comment threads."""
import json
import re
import threading

import httpx
import pytest
from playwright.sync_api import expect

from redline.store import ReviewStore

from test_review_flow import item, make_review, open_review, server  # noqa: F401  (server is a fixture)

pytestmark = [pytest.mark.e2e, pytest.mark.latex]

REPLY = "Because **it suffices**: $a_s^* = b_s$ and `code_here` too.\n\n- first point\n- second point\n\n<img src=x onerror=alert(1)> <script>alert(2)</script>"


def api(server, key, path, **body):
    r = httpx.post(f"{server.url}/api/reviews/{key}{path}", json=body, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()


def test_comment_reply_and_markers(page, server, tmp_path):
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    claude = page.locator("[data-testid=claude]")
    expect(claude).to_have_text("Claude: not attached")

    item(page, "A1").click()
    box = item(page, "A1").locator("[data-testid=comment-box]")
    box.fill("Why not keep the reference to Theorem 1.1?")
    item(page, "A1").locator("[data-testid=comment-send]").click()
    mine = item(page, "A1").locator(".msg[data-author=user]")
    expect(mine).to_contain_text("Why not keep the reference to Theorem 1.1?")
    expect(box).to_have_value("")
    expect(item(page, "A1")).to_have_attribute("data-thread", "waiting")
    expect(page.locator(".pdfview.active .region[data-change=A1]").first).to_have_attribute("data-thread", "waiting")
    expect(claude).to_have_text("Claude: not attached · 1 waiting")
    saved = json.loads((store.folder / "threads.json").read_text())
    assert saved[0]["messages"][0]["text"] == "Why not keep the reference to Theorem 1.1?"

    api(server, key, "/threads/c:A1/messages", author="claude", text=REPLY)
    answer = item(page, "A1").locator(".msg[data-author=claude]")
    expect(answer).to_be_visible()
    expect(answer.locator(".md strong")).to_have_text("it suffices")
    expect(answer.locator(".katex").first).to_be_visible()
    expect(answer.locator(".md code")).to_have_text("code_here")
    expect(answer.locator(".md li")).to_have_count(2)
    expect(answer.locator("img")).to_have_count(0)
    expect(answer.locator("script")).to_have_count(0)
    expect(answer).to_contain_text("<img src=x onerror=alert(1)>")
    assert dialogs == []
    expect(item(page, "A1")).to_have_attribute("data-thread", "replied")
    expect(claude).to_have_text("Claude: not attached")

    item(page, "A1").locator(".head").click()
    expect(item(page, "A1")).to_have_attribute("data-thread", "open")
    assert ReviewStore(store.folder).thread("c:A1").waiting is None

    box.fill("Thanks, clear.")
    box.press("Meta+Enter")
    expect(item(page, "A1").locator(".msg[data-author=user]")).to_have_count(2)
    expect(item(page, "A1")).to_have_attribute("data-thread", "waiting")


def test_a_half_typed_comment_survives_updates(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A1").click()
    box = item(page, "A1").locator("[data-testid=comment-box]")
    box.click()
    page.keyboard.type("half a thought")
    api(server, key, "/changes/A2/decision", status="approved")
    expect(item(page, "A2")).to_have_attribute("data-status", "approved")
    expect(box).to_have_value("half a thought")
    expect(box).to_be_focused()
    page.keyboard.type(" and the rest")
    expect(box).to_have_value("half a thought and the rest")
    # typing letters that are shortcuts elsewhere must not decide anything
    assert ReviewStore(store.folder).change("A1").status == "proposed"


def test_revision_shows_the_version_and_the_previous_one(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A1").click()
    api(server, key, "/changes/A1/revise", edits=[{"old": "its representation holds almost surely.", "new": "its representation holds along every path."}], note="Reworded.")
    expect(item(page, "A1").locator("[data-testid=version]")).to_have_text("v2")
    expect(item(page, "A1").locator(".msg[data-author=claude]")).to_contain_text("Reworded.")
    item(page, "A1").locator("[data-testid=previous-versions] summary").click()
    expect(item(page, "A1").locator("[data-testid=previous-versions]")).to_contain_text("holds pathwise.")
    expect(page.locator(".pdfview.active .region[data-change=A1]").first).to_be_visible(timeout=60_000)


def test_indicator_shows_a_listening_session(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    claude = page.locator("[data-testid=claude]")
    expect(claude).to_have_text("Claude: not attached")
    waiter = threading.Thread(target=lambda: httpx.post(f"{server.url}/api/reviews/{key}/wait", json={"known": [], "timeout": 8}, timeout=30))
    waiter.start()
    expect(claude).to_have_text("Claude: listening", timeout=5_000)
    waiter.join()
    page.goto(f"{server.url}/#/")
    expect(page.locator(f"[data-testid=review-card][data-key={key}]")).to_contain_text(re.compile("4 undecided"))


def test_draft_survives_reload_and_a_double_send_sends_once(page, server, tmp_path):
    """Review findings M2 and M3."""
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A2").click()
    box = item(page, "A2").locator("[data-testid=comment-box]")
    box.fill("a thought I have not sent")
    page.reload()
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=30_000)
    item(page, "A2").click()
    expect(item(page, "A2").locator("[data-testid=comment-box]")).to_have_value("a thought I have not sent")
    page.goto(f"{server.url}/#/")
    page.goto(f"{server.url}/#/review/{key}")
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=30_000)
    item(page, "A2").click()
    box = item(page, "A2").locator("[data-testid=comment-box]")
    expect(box).to_have_value("a thought I have not sent")
    box.press("Meta+Enter")
    box.press("Meta+Enter")
    expect(item(page, "A2").locator(".msg[data-author=user]")).to_have_count(1)
    page.wait_for_timeout(500)
    assert len(json.loads((store.folder / "threads.json").read_text())[0]["messages"]) == 1
    expect(box).to_have_value("")
    page.reload()
    item(page, "A2").click()
    expect(item(page, "A2").locator("[data-testid=comment-box]")).to_have_value("")


def test_previous_versions_stay_open_and_display_maths_is_not_a_list(page, server, tmp_path):
    """Review findings M4 and M5."""
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A1").click()
    api(server, key, "/changes/A1/revise", edits=[{"old": "its representation holds almost surely.", "new": "its representation holds along every path."}], note="Reworded.")
    versions = item(page, "A1").locator("[data-testid=previous-versions]")
    versions.locator("summary").click()
    expect(versions).to_have_attribute("open", "")
    api(server, key, "/changes/A3/decision", status="approved")
    expect(item(page, "A3")).to_have_attribute("data-status", "approved")
    expect(item(page, "A1").locator("[data-testid=previous-versions]")).to_have_attribute("open", "")

    api(server, key, "/threads", change="A1", text="show me")
    api(server, key, "/threads/c:A1/messages", author="claude", answers="m2", text="The drift is\n$$\na_s = b_s\n- c_s\n+ d_s\n$$\nas claimed.\n\n- a real bullet")
    answer = item(page, "A1").locator(".msg[data-author=claude]").last
    expect(answer.locator(".katex-display")).to_have_count(1)
    expect(answer.locator(".md li")).to_have_count(1)
    expect(answer.locator(".md li")).to_have_text("a real bullet")


def test_note_under_the_box_says_whether_anyone_is_listening(page, server, tmp_path):
    """Review finding M12."""
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A1").click()
    item(page, "A1").locator("[data-testid=comment-box]").fill("anyone there?")
    item(page, "A1").locator("[data-testid=comment-send]").click()
    note = item(page, "A1").locator("[data-testid=thread-note]")
    expect(note).to_contain_text("no Claude session is attached")
    waiter = threading.Thread(target=lambda: httpx.post(f"{server.url}/api/reviews/{key}/wait", json={"known": ["comment:c:A1:m1"], "timeout": 6}, timeout=30))
    waiter.start()
    expect(note).to_contain_text("Claude is listening", timeout=5_000)
    waiter.join()
