import json

import pytest

from redline import latex, passages, store as store_mod
from redline.applying import apply_approved
from redline.build import build_review, load_state
from redline.server import create_app
from redline.service import Service
from redline.store import ReviewStore

from conftest import short
from test_server import local_client

pytestmark = pytest.mark.latex


def line_of(text, needle):
    for n, line in enumerate(text.split("\n")):
        if needle in line:
            return n
    raise AssertionError(needle)


def view_files(store, view):
    state = load_state(store)
    pdf = store.build_dir / state.views[view].pdf
    return pdf, store.build_dir / f"{pdf.parent.name}.tex"


def point_in(store, view, needle):
    """A point inside the typeset paragraph whose source line contains ``needle``, as a rectangle."""
    pdf, tex = view_files(store, view)
    line = line_of(tex.read_text(), needle) + 1
    box = max(latex.line_boxes(pdf, tex, line), key=lambda b: b.w)
    return {"page": box.page, "rect": {"x": box.x + 20, "y": box.y + 1, "w": 60, "h": box.h - 2}}


@pytest.fixture
def env(mini_store):
    assert build_review(mini_store).status == "ok"
    key = store_mod.register(mini_store.folder)
    service = Service()
    return type("Env", (), dict(key=key, service=service, client=local_client(create_app(service)), store=mini_store))


def comment(env, view, needle, quote, text="What does this mean?"):
    p = point_in(env.store, view, needle)
    return env.client.post(f"/api/reviews/{env.key}/threads", json={"passage": {"view": view, "page": p["page"], "quote": quote, "rects": [p["rect"]]}, "text": text})


def base_index(env, needle):
    return line_of(env.store.base_text(), needle)


def test_source_line_finds_the_paragraph(env):
    pdf, tex = view_files(env.store, "original")
    p = point_in(env.store, "original", "Paragraph two")
    line = latex.source_line(pdf, tex, p["page"], p["rect"]["x"], p["rect"]["y"] + 3)
    assert line == line_of(tex.read_text(), "Paragraph two") + 1


def test_view_lines_map_back_to_the_base(env):
    want = base_index(env, "Paragraph two")
    for view in ("original", "proposed", "changes"):
        _, tex = view_files(env.store, view)
        line = line_of(tex.read_text(), "Paragraph two") + 1
        assert passages.to_base_line(env.store, view, line) == want, view
    _, diff = view_files(env.store, "changes")
    struck = line_of(diff.read_text(), "five is redundant") + 1
    got = passages.to_base_line(env.store, "changes", struck)
    assert base_index(env, "Paragraph four") <= got <= base_index(env, "Paragraph six")


def test_passage_comment_is_anchored_and_owed(env):
    r = comment(env, "changes", "Paragraph two", "recalls the driver and its transition densities")
    assert r.status_code == 200, r.text
    t = r.json()
    a = t["anchor"]["passage"]
    assert t["id"] == "p1" and t["waiting"] == "claude"
    assert a["view"] == "changes" and a["quote"] == "recalls the driver and its transition densities"
    assert a["base_line"] == base_index(env, "Paragraph two") and a["detached"] is False
    assert a["build"] == load_state(env.store).build_id and a["rects"]
    assert comment(env, "original", "Paragraph four", "continues on the second page").json()["id"] == "p2"
    assert [x["id"] for x in env.client.get(f"/api/reviews/{env.key}").json()["threads"]] == ["p1", "p2"]

    item = env.service.pending(env.key)[0]
    assert item["kind"] == "comment" and short(item["token"]) == "comment:p1:m1"
    text = item["text"]
    for needle in ("recalls the driver and its transition densities", f"mini.tex line {a['base_line'] + 1}", "Paragraph two recalls the driver", "What does this mean?", f"redline reply {env.key} p1 --answers m1", "redline propose", "Do not edit"):
        assert needle in text, needle
    env.service.reply(env.key, "p1", "It means this.", answers="m1")
    assert [short(i["token"]) for i in env.service.pending(env.key)] == ["comment:p2:m1"]


def test_passage_gets_regions_in_every_view_after_a_build(env):
    comment(env, "changes", "Paragraph two", "recalls the driver")
    assert build_review(ReviewStore(env.store.folder), force=True).status == "ok"
    reg = json.loads((env.store.build_dir / "regions.json").read_text())
    for view in ("original", "changes", "proposed"):
        boxes = reg["passages"][view]["p1"]
        assert boxes and {b["page"] for b in boxes} == {1}, view


def test_apply_moves_a_passage_with_its_text_and_detaches_one_whose_text_is_gone(env):
    comment(env, "original", "Paragraph six", "closes the section")
    comment(env, "original", "Paragraph five", "is redundant")
    env.client.post(f"/api/reviews/{env.key}/changes/A3/decision", json={"status": "approved"})
    env.service.wait_idle(env.key)
    out = env.client.post(f"/api/reviews/{env.key}/apply", json={"ids": ["A3"]}).json()
    assert out["ok"], out
    env.service.wait_idle(env.key, timeout=60)
    s = ReviewStore(env.store.folder)
    six, five = s.thread("p1").anchor["passage"], s.thread("p2").anchor["passage"]
    assert six["detached"] is False and six["base_line"] == line_of(s.base_text(), "Paragraph six")
    assert five["detached"] is True
    assert "not placed" in env.service.pending(env.key)[1]["text"] and "removed when changes were applied" in env.service.pending(env.key)[1]["text"]


def test_rebase_keeps_a_passage_on_its_text(env):
    comment(env, "original", "Paragraph two", "recalls the driver")
    before = base_index(env, "Paragraph two")
    env.store.main.write_text("% a line added outside\n" + env.store.main.read_text())
    assert env.client.post(f"/api/reviews/{env.key}/rebase").status_code == 202
    env.service.wait_idle(env.key, timeout=60)
    a = ReviewStore(env.store.folder).thread("p1").anchor["passage"]
    assert a["base_line"] == before + 1 and a["detached"] is False


def test_bad_passage_requests_are_refused(env):
    p = point_in(env.store, "original", "Paragraph two")
    good = {"view": "original", "page": p["page"], "quote": "recalls", "rects": [p["rect"]]}
    url = f"/api/reviews/{env.key}/threads"
    assert env.client.post(url, json={"passage": good, "text": "  "}).status_code == 422
    assert env.client.post(url, json={"passage": {**good, "quote": ""}, "text": "q"}).status_code == 422
    assert env.client.post(url, json={"passage": {**good, "view": "nonsense"}, "text": "q"}).status_code == 422
    assert env.client.post(url, json={"passage": {**good, "rects": []}, "text": "q"}).status_code == 422
    assert env.client.post(url, json={"text": "q"}).status_code == 422
    assert ReviewStore(env.store.folder).threads == []


def built_id(env):
    return json.loads((env.store.build_dir / "lines.json").read_text())["build_id"]


def test_a_new_passage_is_marked_in_every_view_at_once(env):
    """Review finding I6 (stage 3): no rebuild needed before the other views show it."""
    assert comment(env, "changes", "Paragraph two", "recalls the driver").status_code == 200
    reg = json.loads((env.store.build_dir / "regions.json").read_text())
    for view in ("original", "changes", "proposed"):
        assert reg["passages"][view]["p1"], view


def test_passage_from_a_document_that_is_no_longer_on_disk_is_placed_by_its_quote(env):
    """Review finding I2 (stage 3): rectangles from another build must not be turned into a line."""
    p = point_in(env.store, "changes", "closes the section")  # deliberately the wrong place
    stale = {"view": "changes", "page": p["page"], "rects": [p["rect"]], "build": "an-older-build"}
    url = f"/api/reviews/{env.key}/threads"
    a = env.client.post(url, json={"passage": {**stale, "quote": "recalls the driver and its transition densities, which exist"}, "text": "q"}).json()["anchor"]["passage"]
    assert a["base_line"] == base_index(env, "Paragraph two") and a["detached"] is False
    assert a["build"] == "an-older-build"  # its rectangles belong to that document, not the current one
    lost = env.client.post(url, json={"passage": {**stale, "quote": "words that are nowhere in the source at all"}, "text": "q"}).json()["anchor"]["passage"]
    assert lost["base_line"] is None and lost["detached"] is True and "could not be placed" in lost["detached_reason"]
    current = env.client.post(url, json={"passage": {"view": "changes", "page": p["page"], "rects": [p["rect"]], "quote": "anything", "build": built_id(env)}, "text": "q"}).json()["anchor"]["passage"]
    assert current["base_line"] == base_index(env, "closes the section")


def test_the_block_does_not_claim_a_line_once_the_file_has_changed(env):
    """Review finding I3 (stage 3)."""
    comment(env, "original", "Paragraph two", "recalls the driver")
    assert "has changed" not in env.service.pending(env.key)[0]["text"]
    env.store.main.write_text("% edited outside\n" + env.store.main.read_text())
    text = env.service.pending(env.key)[0]["text"]
    assert "has changed" in text


def test_label_route_gives_the_pdf_page_not_the_printed_one(env):
    """Stage 3 review, minor: front matter with roman page numbers must not break the jump."""
    where = env.client.get(f"/api/reviews/{env.key}/labels/sec:next", params={"view": "original"}).json()
    assert where["page"] == 2 and where["box"]["page"] == 2


def test_a_selection_with_an_empty_build_id_is_placed_by_its_words(env):
    """Review finding M2 (later review): the page sends an empty id when it was showing the previous PDF."""
    p = point_in(env.store, "changes", "closes the section")  # the wrong place on purpose
    r = env.client.post(f"/api/reviews/{env.key}/threads", json={"passage": {"view": "changes", "page": p["page"], "rects": [p["rect"]], "build": "",
                        "quote": "recalls the driver and its transition densities, which exist"}, "text": "q"})
    assert r.json()["anchor"]["passage"]["base_line"] == base_index(env, "Paragraph two")
