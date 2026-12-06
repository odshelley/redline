"""Browser tests for commenting on any passage of the document."""
import json
import shutil

import httpx
import pytest
from playwright.sync_api import expect

from redline import store as store_mod
from redline.store import ReviewStore

from conftest import FIXTURES
from test_review_flow import item, make_review, open_review, server  # noqa: F401

pytestmark = [pytest.mark.e2e, pytest.mark.latex]


def span(page, text):
    loc = page.locator(".pdfview.active .textLayer span", has_text=text).first
    expect(loc).to_be_visible(timeout=30_000)
    return loc


def drag_over(page, start, end=None, inset=3):
    """Select text by dragging from the start of one text-layer span to the end of another."""
    a = start.bounding_box()
    b = (end or start).bounding_box()
    page.mouse.move(a["x"] + inset, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=6)
    page.mouse.move(b["x"] + b["width"] - inset, b["y"] + b["height"] / 2, steps=6)
    page.mouse.up()


def comment_on_selection(page, text):
    page.locator("[data-testid=passage-comment]").click()
    composer = page.locator("[data-testid=passage-composer]")
    expect(composer).to_be_visible()
    composer.locator("textarea").fill(text)
    composer.locator("[data-testid=passage-send]").click()
    expect(composer).to_be_hidden()


def test_select_comment_reply_and_find_it_again(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    drag_over(page, span(page, "Paragraph two recalls"))
    expect(page.locator("[data-testid=passage-comment]")).to_be_visible()
    comment_on_selection(page, "Why do the densities exist?")

    expect(page.locator("[data-testid=tab-comments]")).to_contain_text("1")
    entry = page.locator("[data-testid=passage-item][data-thread-id=p1]")
    expect(entry).to_be_visible()
    expect(entry).to_contain_text("recalls the driver")
    expect(entry.locator(".msg[data-author=user]")).to_contain_text("Why do the densities exist?")
    # With no resolved conversations there is no toggle, and nothing stray in its place.
    expect(page.locator(".panel .items")).not_to_contain_text("null")
    expect(page.locator(".pdfview.active .passage[data-thread-id=p1]").first).to_be_visible()
    expect(page.locator("[data-testid=claude]")).to_contain_text("1 waiting")
    anchor = json.loads((store.folder / "threads.json").read_text())[0]["anchor"]["passage"]
    assert anchor["view"] == "changes" and "recalls the driver" in anchor["quote"]
    assert anchor["base_line"] == next(n for n, l in enumerate(store.base_text().split("\n")) if "Paragraph two" in l)
    assert ReviewStore(store.folder).change("A1").status == "proposed"  # selecting text decided nothing

    r = httpx.post(f"{server.url}/api/reviews/{key}/threads/p1/messages", json={"author": "claude", "answers": "m1", "text": "Because the driver is a **Lévy process** with $f_t$ smooth."})
    assert r.status_code == 200
    expect(entry.locator(".msg[data-author=claude] .md strong")).to_have_text("Lévy process")
    entry.locator("[data-testid=comment-box]").fill("Thanks.")
    entry.locator("[data-testid=comment-send]").click()
    expect(entry.locator(".msg[data-author=user]")).to_have_count(2)

    page.locator("[data-testid=tab-changes]").click()
    expect(item(page, "A1")).to_be_visible()
    page.locator(".pdfview.active .pmark[data-thread-id=p1]").click()
    expect(entry).to_be_visible()
    expect(entry).to_have_class(__import__("re").compile(r"\bselected\b"))

    # after a rebuild the passage is still marked (now at paragraph level)
    page.locator("[data-testid=tab-changes]").click()
    item(page, "A2").click()
    page.keyboard.press("r")
    expect(page.locator(".pdfview.active .region[data-change=A2]")).to_have_count(0, timeout=60_000)
    expect(page.locator(".pdfview.active .passage[data-thread-id=p1]").first).to_be_visible()


def test_text_inside_a_changed_region_can_be_selected_and_clicked(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    target = span(page, "Paragraph one states")
    box = target.bounding_box()
    page.mouse.click(box["x"] + 30, box["y"] + box["height"] / 2)
    expect(item(page, "A1")).to_have_class(__import__("re").compile(r"\bselected\b"))
    drag_over(page, target)
    expect(page.locator("[data-testid=passage-comment]")).to_be_visible()
    assert "aragraph one states" in page.evaluate("window.getSelection().toString()")  # the drag starts just inside the first letter
    page.keyboard.press("Escape")
    expect(page.locator("[data-testid=passage-comment]")).to_be_hidden()


def test_selection_across_a_paragraph_and_a_display_makes_one_passage(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    drag_over(page, span(page, "Paragraph three uses"), page.locator(".pdfview.active .textLayer span", has_text="(1)").first)
    comment_on_selection(page, "Is this the right display?")
    threads = json.loads((store.folder / "threads.json").read_text())
    assert len(threads) == 1 and "aragraph three uses" in threads[0]["anchor"]["passage"]["quote"]
    assert len(threads[0]["anchor"]["passage"]["rects"]) >= 2


def test_reading_mode_has_no_changes_and_opens_on_comments(page, server, tmp_path):
    project = tmp_path / "read" / "paper dir"
    project.mkdir(parents=True)
    for f in ("mini.tex", "mini_macros.tex"):
        shutil.copy(FIXTURES / "mini" / f, project / f)
    store = ReviewStore.create(project / "mini.tex", "reading", "Just reading", [], None)
    key = store_mod.register(store.folder)
    page.goto(f"{server.url}/#/review/{key}")
    expect(span(page, "Paragraph two recalls")).to_be_visible(timeout=60_000)
    expect(page.locator("[data-testid=apply]")).to_be_hidden()
    expect(page.locator(".segmented")).to_be_hidden()
    expect(page.locator("[data-testid=comments-empty]")).to_contain_text("Select")
    drag_over(page, span(page, "Paragraph two recalls"))
    comment_on_selection(page, "A question while reading.")
    expect(page.locator("[data-testid=passage-item][data-thread-id=p1]")).to_be_visible()
    assert store.main.read_bytes() == (FIXTURES / "mini" / "mini.tex").read_bytes()


def test_references_in_a_reply_jump_to_the_place(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A3").click()
    expect(page.locator(".pdfview.active .page[data-page='2'] canvas")).to_be_visible()
    httpx.post(f"{server.url}/api/reviews/{key}/threads", json={"change": "A3", "text": "where is that proved?"})
    r = httpx.post(f"{server.url}/api/reviews/{key}/threads/c:A3/messages", json={"author": "claude", "answers": "m1", "text": "See Theorem~\\ref{thm:main}, \\eqref{eq:one} and \\ref{nope}."})
    assert r.status_code == 200
    answer = item(page, "A3").locator(".msg[data-author=claude]")
    links = answer.locator("a.ref")
    expect(links).to_have_count(2)
    expect(links.nth(0)).to_have_text("1.1")
    expect(links.nth(1)).to_have_text("(1)")
    expect(answer).to_contain_text("nope")
    expect(answer).not_to_contain_text("\\ref")
    links.nth(0).click()
    expect(page.locator(".pdfview.active .page[data-page='1'] .flash")).to_be_visible(timeout=5_000)
    expect(page.locator(".pdfview.active .textLayer span", has_text="Theorem 1.1").first).to_be_in_viewport()
    expect(item(page, "A3")).to_have_class(__import__("re").compile(r"\bselected\b"))


def test_typing_in_the_composer_never_decides_anything_even_if_the_document_rebuilds(page, server, tmp_path):
    """Review finding C1 (stage 3): a rebuild while typing must not turn keystrokes into shortcuts."""
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A4").click()  # a change is selected, as in normal use
    drag_over(page, span(page, "Paragraph two recalls"))
    page.locator("[data-testid=passage-comment]").click()
    box = page.locator("[data-testid=passage-composer] textarea")
    box.click()
    page.keyboard.type("a fa")
    # the document rebuilds (someone rejects a change through the API), and the window is resized
    httpx.post(f"{server.url}/api/reviews/{key}/changes/A2/decision", json={"status": "rejected"})
    expect(page.locator(".pdfview.active .region[data-change=A2]")).to_have_count(0, timeout=60_000)
    page.set_viewport_size({"width": 1300, "height": 800})
    page.wait_for_timeout(400)
    expect(box).to_be_focused()
    page.keyboard.type("ir summary")
    expect(box).to_have_value("a fair summary")
    s = ReviewStore(store.folder)
    assert [c.status for c in s.changes] == ["proposed", "rejected", "proposed", "proposed"]
    page.locator("[data-testid=passage-note]").click()
    expect(page.locator("[data-testid=passage-item][data-thread-id=p1] .msg[data-note]")).to_contain_text("a fair summary")


def test_shortcuts_only_act_on_what_the_panel_shows(page, server, tmp_path):
    """Review finding I4 (stage 3)."""
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A4").click()
    page.locator("[data-testid=tab-comments]").click()
    page.keyboard.press("r")
    page.keyboard.press("a")
    page.wait_for_timeout(300)
    assert ReviewStore(store.folder).change("A4").status == "proposed"
    # clicking a change in the document brings the Changes tab back with it selected
    page.locator(".pdfview.active .region[data-change=A1] .badge").first.click()
    expect(item(page, "A1")).to_be_visible()
    expect(item(page, "A1")).to_have_class(__import__("re").compile(r"\bselected\b"))
    page.keyboard.press("a")
    expect(item(page, "A1")).to_have_attribute("data-status", "approved")


def test_selection_across_two_pages_and_into_white_space(page, server, tmp_path):
    """Review findings I1 and I5 (stage 3)."""
    page.set_viewport_size({"width": 1500, "height": 1000})  # tall enough to see the top of page 2 when zoomed out
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    # a drag that ends in the white space right of a line selects that line, not the rest of the page
    line = span(page, "Paragraph two recalls")
    a = line.bounding_box()
    sheet = page.locator(".pdfview.active .page[data-page='1']").bounding_box()
    page.mouse.move(a["x"] + 3, a["y"] + a["height"] / 2)  # not the exact middle of a letter, where a synthetic drag selects nothing
    page.mouse.down()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2, steps=5)
    page.mouse.move(sheet["x"] + sheet["width"] - 25, a["y"] + a["height"] / 2, steps=5)
    page.mouse.up()
    picked = page.evaluate("window.getSelection().toString()")
    assert "ragraph two recalls" in picked and len(picked) < 130, picked
    page.keyboard.press("Escape")

    # zoom out until both pages are in sight, then select from page 1 into page 2
    for _ in range(4):
        page.locator("button.zoom", has_text="−").click()
    page.wait_for_timeout(600)
    drag_over(page, span(page, "Paragraph three uses"), span(page, "Paragraph four continues"))
    page.locator("[data-testid=passage-comment]").click()
    composer = page.locator("[data-testid=passage-composer]")
    composer.locator("textarea").fill("spans two pages")
    composer.locator("[data-testid=passage-note]").click()
    expect(composer).to_be_hidden()
    p = json.loads((store.folder / "threads.json").read_text())[0]["anchor"]["passage"]
    base = store.base_text().split("\n")
    assert p["page"] == 1 and p["base_line"] == next(n for n, l in enumerate(base) if "Paragraph three" in l)
    assert "aragraph three uses" in p["quote"] and "Paragraph four" in p["quote"]
    assert "A1" not in p["quote"] and "A2" not in p["quote"]  # badge labels are not part of the text
    assert all(r["h"] < 40 for r in p["rects"]), p["rects"]
    assert {r["page"] for r in p["rects"]} == {1, 2}
