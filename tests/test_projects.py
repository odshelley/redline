import os
import time

import pytest

from redline import appconfig, projects, store as store_mod
from redline.server import create_app
from redline.service import Service
from redline.store import ReviewStore

from test_server import StubBuilder, local_client

DOC = "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n"


@pytest.fixture
def root(tmp_path, redline_home):
    r = tmp_path / "Projects"
    (r / "alpha" / "paper").mkdir(parents=True)
    (r / "alpha" / "paper" / "main.tex").write_text(DOC)
    (r / "alpha" / "paper" / "macros.tex").write_text("\\newcommand{\\x}{x}\n")           # not a document
    (r / "alpha" / "paper" / "old.tex").write_text("% draft\n" + DOC)
    os.utime(r / "alpha" / "paper" / "old.tex", (time.time() - 5000, time.time() - 5000))
    (r / "alpha" / ".venv" / "lib").mkdir(parents=True)
    (r / "alpha" / ".venv" / "lib" / "x.tex").write_text(DOC)
    (r / "alpha" / "node_modules" / "p").mkdir(parents=True)
    (r / "alpha" / "node_modules" / "p" / "y.tex").write_text(DOC)
    (r / "alpha" / "paper" / ".redline" / "r" / "build").mkdir(parents=True)
    (r / "alpha" / "paper" / ".redline" / "r" / "build" / "original.tex").write_text(DOC)
    (r / "alpha" / "a" / "b" / "c" / "d").mkdir(parents=True)
    (r / "alpha" / "a" / "b" / "c" / "d" / "deep.tex").write_text(DOC)                       # too deep
    (r / "beta").mkdir()
    (r / "beta" / "notes.tex").write_text(DOC)
    (r / "gamma").mkdir()                                                                    # no papers
    redline_home.mkdir(parents=True, exist_ok=True)
    (redline_home / "config.toml").write_text(f'roots = ["{r}"]\n')
    return r


def test_config_defaults_and_setting_the_switch(redline_home):
    cfg = appconfig.load()
    assert cfg.auto_answer is False and cfg.claude == ["claude"] and cfg.roots == ["~/Projects"]
    appconfig.set_auto_answer(True)
    assert appconfig.load().auto_answer is True
    appconfig.set_auto_answer(False)
    assert appconfig.load().auto_answer is False and appconfig.load().roots == ["~/Projects"]


def test_setting_the_switch_keeps_the_other_settings(root, redline_home):
    appconfig.set_auto_answer(True)
    cfg = appconfig.load()
    assert cfg.auto_answer is True and cfg.roots == [str(root)]


def test_scan_finds_papers_and_skips_noise(root):
    found = projects.scan([str(root)])
    assert [p["project"] for p in found] == ["alpha", "beta"]
    alpha = found[0]
    assert [x["name"] for x in alpha["papers"]] == ["main.tex", "old.tex"]  # newest first, no macros, no noise
    assert alpha["papers"][0]["path"] == str(root / "alpha" / "paper" / "main.tex")
    assert alpha["papers"][0]["where"] == "paper/main.tex"
    assert found[1]["papers"][0]["name"] == "notes.tex"


def test_scan_leaves_out_links_it_would_refuse_to_open(root, tmp_path):
    """Review finding M7 (later review)."""
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "linked.tex").write_text(DOC)
    (root / "beta" / "linked.tex").symlink_to(outside / "linked.tex")
    (root / "delta").symlink_to(outside)
    found = projects.scan([str(root)])
    assert [p["project"] for p in found] == ["alpha", "beta"]
    assert [x["name"] for x in found[1]["papers"]] == ["notes.tex"]


def test_scan_survives_a_missing_root(root):
    assert projects.scan(["/no/such/folder", str(root)])[0]["project"] == "alpha"


@pytest.fixture
def client(root):
    return local_client(create_app(Service(builder=StubBuilder())))


def test_projects_route_marks_papers_that_have_reviews(root, client):
    main = root / "alpha" / "paper" / "main.tex"
    s = ReviewStore.create(main, "r1", "My review", [], None)
    key = store_mod.register(s.folder)
    data = client.get("/api/projects").json()
    paper = data[0]["papers"][0]
    assert paper["name"] == "main.tex" and paper["reviews"] == [{"key": key, "title": "My review", "changes": 0}]
    assert data[0]["papers"][1]["reviews"] == []


def test_open_creates_a_reading_review_then_reuses_it(root, client):
    main = root / "beta" / "notes.tex"
    first = client.post("/api/open", json={"path": str(main)})
    assert first.status_code == 200, first.text
    key = first.json()["key"]
    s = ReviewStore(store_mod.registry()[key])
    assert s.changes == [] and s.main == main.resolve() and s.review.title == "notes"
    assert client.post("/api/open", json={"path": str(main)}).json()["key"] == key
    assert len(store_mod.registry()) == 1


def test_open_refuses_what_is_not_a_paper_under_the_roots(root, client, tmp_path):
    outside = tmp_path / "elsewhere.tex"
    outside.write_text(DOC)
    assert client.post("/api/open", json={"path": str(outside)}).status_code == 403
    assert client.post("/api/open", json={"path": str(root / "alpha" / "paper" / "macros.tex")}).status_code == 422
    assert client.post("/api/open", json={"path": str(root / "nope.tex")}).status_code == 404
    assert client.post("/api/open", json={"path": str(root / "alpha" / "paper" / ".." / ".." / ".." / "elsewhere.tex")}).status_code in (403, 404)
    assert store_mod.registry() == {}


def test_one_unreadable_review_does_not_break_opening_papers(root, client):
    """Review finding I4 (later review)."""
    bad = ReviewStore.create(root / "alpha" / "paper" / "main.tex", "bad", "Bad", [], None)
    store_mod.register(bad.folder)
    (bad.folder / "changes.json").write_text("{ not json")
    r = client.post("/api/open", json={"path": str(root / "beta" / "notes.tex")})
    assert r.status_code == 200, r.text


def test_the_switch_does_not_write_over_a_settings_file_it_cannot_read(root, redline_home):
    (redline_home / "config.toml").write_text('roots = ["somewhere"\nmodel = "x"\n')   # a syntax error
    with pytest.raises(appconfig.ConfigError):
        appconfig.set_auto_answer(True)
    assert "somewhere" in (redline_home / "config.toml").read_text()


def test_settings_route(root, client):
    assert client.get("/api/settings").json() == {"auto_answer": False, "roots": [str(root)]}
    assert client.put("/api/settings", json={"auto_answer": True}).json()["auto_answer"] is True
    assert appconfig.load().auto_answer is True
