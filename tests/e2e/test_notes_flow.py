"""Browser tests for notes to oneself: calculations in the margin."""
import json

import pytest
from playwright.sync_api import expect

from redline.store import ReviewStore

from test_passages_flow import drag_over, span
from test_review_flow import item, make_review, open_review, server  # noqa: F401

pytestmark = [pytest.mark.e2e, pytest.mark.latex]

CALC = "Check: $$\\int_0^1 x\\,\\mathrm{d}x = \\tfrac12$$ so the bound holds."


def test_a_calculation_saved_as_a_note_on_a_passage(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    drag_over(page, span(page, "Paragraph two recalls"))
    page.locator("[data-testid=passage-comment]").click()
    composer = page.locator("[data-testid=passage-composer]")
    composer.locator("textarea").fill(CALC)
    expect(composer.locator("[data-testid=passage-preview] .katex-display")).to_be_visible()
    composer.locator("[data-testid=passage-note]").click()
    expect(composer).to_be_hidden()

    entry = page.locator("[data-testid=passage-item][data-thread-id=p1]")
    note = entry.locator(".msg[data-note]")
    expect(note.locator(".katex-display")).to_be_visible()
    expect(note).to_contain_text("so the bound holds.")
    expect(entry).to_have_attribute("data-thread", "note")
    expect(page.locator(".pdfview.active .pmark[data-thread-id=p1]")).to_have_attribute("data-thread", "note")
    expect(page.locator("[data-testid=claude]")).to_have_text("Claude: not attached")
    saved = json.loads((store.folder / "threads.json").read_text())[0]
    assert saved["waiting"] is None and saved["messages"][0]["note"] is True and saved["messages"][0]["text"] == CALC

    page.reload()
    expect(page.locator(".pdfview.active .passage[data-thread-id=p1]").first).to_be_visible(timeout=30_000)
    page.locator(".pdfview.active .pmark[data-thread-id=p1]").click()
    note = page.locator("[data-testid=passage-item][data-thread-id=p1] .msg[data-note]")
    expect(note.locator(".katex-display")).to_be_visible()

    note.locator("[data-testid=note-edit]").click()
    box = note.locator("[data-testid=note-edit-box]")
    expect(box).to_have_value(CALC)
    box.fill("Corrected: $a+b=c$.")
    note.locator("[data-testid=note-save]").click()
    expect(note).to_contain_text("Corrected:")
    expect(note).to_contain_text("edited")
    assert ReviewStore(store.folder).thread("p1").messages[0].text == "Corrected: $a+b=c$."

    page.on("dialog", lambda d: d.accept())
    note.locator("[data-testid=note-delete]").click()
    expect(page.locator("[data-testid=passage-item]")).to_have_count(0)
    expect(page.locator(".pdfview.active .passage")).to_have_count(0)
    assert ReviewStore(store.folder).threads == []


def test_notes_and_questions_in_a_change_thread(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A1").click()
    box = item(page, "A1").locator("[data-testid=comment-box]")
    box.fill("Note to self: compare with $\\xi_t$ in Section 3.")
    expect(item(page, "A1").locator("[data-testid=comment-preview] .katex")).to_be_visible()
    item(page, "A1").locator("[data-testid=comment-note]").click()
    expect(item(page, "A1").locator(".msg[data-note] .katex")).to_be_visible()
    expect(box).to_have_value("")
    expect(item(page, "A1")).to_have_attribute("data-thread", "note")
    expect(page.locator("[data-testid=claude]")).to_have_text("Claude: not attached")

    box.fill("second note")
    box.press("Meta+Shift+Enter")
    expect(item(page, "A1").locator(".msg[data-note]")).to_have_count(2)
    assert ReviewStore(store.folder).thread("c:A1").waiting is None

    box.fill("And a real question.")
    item(page, "A1").locator("[data-testid=comment-send]").click()
    expect(item(page, "A1")).to_have_attribute("data-thread", "waiting")
    expect(page.locator("[data-testid=claude]")).to_have_text("Claude: not attached · 1 waiting")
    messages = ReviewStore(store.folder).thread("c:A1").messages
    assert [m.note for m in messages] == [True, True, False]
    # only notes offer edit and delete
    expect(item(page, "A1").locator("[data-testid=note-edit]")).to_have_count(2)


def test_curating_a_conversation(page, server, tmp_path):
    """Keep one of Claude's answers as an editable note, delete the rest, and it stays that way."""
    import httpx

    store, key = make_review(tmp_path)
    open_review(page, server, key)
    post = lambda path, **body: httpx.post(f"{server.url}/api/reviews/{key}{path}", json=body)
    post("/threads", change="A1", text="What does almost surely mean here?")
    post("/threads/c:A1/messages", author="claude", answers="m1", text="It means outside a null set. A second sentence I do not need.")
    item(page, "A1").click()
    thread = item(page, "A1")

    # pressing Save as note with nothing typed explains that the thread is already saved
    thread.locator("[data-testid=comment-note]").click()
    expect(thread.locator("[data-testid=saved-hint]")).to_contain_text("already saved")

    answer = thread.locator(".msg[data-author=claude]")
    answer.locator("[data-testid=msg-keep]").click()
    note = thread.locator(".msg[data-note]")
    expect(note).to_contain_text("from Claude")
    expect(thread.locator(".msg[data-author=claude]")).to_have_count(0)
    note.locator("[data-testid=note-edit]").click()
    note.locator("[data-testid=note-edit-box]").fill("It means outside a null set.")
    note.locator("[data-testid=note-save]").click()
    expect(note).to_contain_text("It means outside a null set.")
    expect(note).not_to_contain_text("second sentence")

    page.on("dialog", lambda d: d.accept())
    thread.locator(".msg[data-author=user]:not([data-note]) [data-testid=msg-delete]").click()
    expect(thread.locator(".msg")).to_have_count(1)
    saved = ReviewStore(store.folder).thread("c:A1")
    assert [(m.note, m.origin, m.text) for m in saved.messages] == [(True, "claude", "It means outside a null set.")]
    assert saved.waiting is None

    page.reload()
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=30_000)
    item(page, "A1").click()
    expect(item(page, "A1").locator(".msg[data-note]")).to_contain_text("It means outside a null set.")


def test_resolving_clears_the_conversation_and_keeps_the_notes(page, server, tmp_path):
    import httpx

    store, key = make_review(tmp_path)
    open_review(page, server, key)
    post = lambda path, **body: httpx.post(f"{server.url}/api/reviews/{key}{path}", json=body)
    rect = {"x": 150, "y": 300, "w": 60, "h": 10}
    for quote in ("first passage", "second passage"):
        post("/threads", passage={"view": "changes", "page": 1, "quote": quote, "rects": [rect]}, text=f"question about the {quote}")
    post("/threads/p1/messages", author="claude", answers="m1", text="An answer worth keeping. And some padding.")
    post("/threads/p2/messages", author="claude", answers="m1", text="An answer I do not need.")
    page.locator("[data-testid=tab-comments]").click()
    expect(page.locator("[data-testid=tab-comments]")).to_contain_text("Comments 2")

    # p1: keep the answer as a note, then resolve: only the note is left
    first = page.locator("[data-testid=passage-item][data-thread-id=p1]")
    first.locator(".head").click()
    first.locator(".msg[data-author=claude] [data-testid=msg-keep]").click()
    expect(first.locator(".msg[data-note]")).to_have_count(1)
    first.locator("[data-testid=thread-resolve]").click()
    expect(first.locator(".msg")).to_have_count(1)
    expect(first.locator(".msg[data-note]")).to_contain_text("An answer worth keeping.")
    expect(first).not_to_contain_text("question about the first passage")
    first.locator("[data-testid=show-conversation]").click()
    expect(first.locator(".msg")).to_have_count(2)

    # p2: nothing kept, so resolving makes it go away
    second = page.locator("[data-testid=passage-item][data-thread-id=p2]")
    second.locator(".head").click()
    second.locator("[data-testid=thread-resolve]").click()
    expect(second).to_have_count(0)
    expect(page.locator("[data-testid=tab-comments]")).to_contain_text("Comments 1")
    saved = ReviewStore(store.folder)
    assert saved.thread("p2").state == "resolved" and len(saved.thread("p2").messages) == 2  # hidden, not destroyed

    # it can be brought back
    page.locator("[data-testid=show-resolved]").click()
    expect(second).to_be_visible()
    second.locator(".head").click()
    second.locator("[data-testid=thread-resolve]").click()  # now reads Reopen
    expect(second.locator("[data-testid=thread-resolve]")).to_have_text("Resolve")  # the reopen has landed
    expect(page.locator("[data-testid=tab-comments]")).to_contain_text("Comments 2")
    assert ReviewStore(store.folder).thread("p2").state == "open"

    # a thread Claude closed with its reply stays in view
    post("/threads", change="A1", text="looks fine")
    post("/threads/c:A1/messages", author="claude", answers="m1", text="Noted.", resolve=True)
    page.locator("[data-testid=tab-changes]").click()
    item(page, "A1").click()
    expect(item(page, "A1").locator(".msg")).to_have_count(2)
    item(page, "A1").locator("[data-testid=thread-resolve]").click()  # Reopen, since it is resolved
    item(page, "A1").locator("[data-testid=thread-resolve]").click()  # the user resolves it himself
    expect(item(page, "A1").locator(".msg")).to_have_count(0)
    expect(item(page, "A1").locator("[data-testid=show-conversation]")).to_be_visible()
