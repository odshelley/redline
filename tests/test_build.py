import json

import pytest

from redline import build, latex
from redline.build import build_review, load_state
from redline.model import Change, Edit
from redline.store import ReviewStore

pytestmark = pytest.mark.latex


def regions(store):
    return json.loads((store.build_dir / "regions.json").read_text())


def pages(reg, view, cid):
    return sorted({b["page"] for b in reg[view][cid]})


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """One full build of the mini review, shared by the read-only tests."""
    import shutil
    from pathlib import Path

    from redline.importer import load_changes
    from conftest import FIXTURES, MINI_SCOPE

    project = tmp_path_factory.mktemp("built") / "paper dir"
    project.mkdir()
    for name in ("mini.tex", "mini_macros.tex"):
        shutil.copy(FIXTURES / "mini" / name, project / name)
    store = ReviewStore.create(project / "mini.tex", "r1", "Mini", load_changes(FIXTURES / "mini" / "mini_changes.json"), MINI_SCOPE)
    state = build_review(store)
    return store, state


def test_build_is_ok_with_three_pdfs(built):
    store, state = built
    assert state.status == "ok" and state.error is None and state.drift is False
    for view in ("original", "changes", "proposed"):
        assert state.views[view].ok and state.views[view].fallback is None
        assert (store.build_dir / state.views[view].pdf).exists()
    assert len(state.build_id) == 12
    assert load_state(store).build_id == state.build_id
    assert not any(c.conflict for c in store.changes)


def test_every_change_has_a_region_in_every_view(built):
    store, _ = built
    reg = regions(store)
    for view in ("original", "changes", "proposed"):
        for cid in ("A1", "A2", "A3", "A4"):
            assert reg[view][cid], (view, cid)
            for b in reg[view][cid]:
                assert b["w"] > 0 and b["h"] > 0


def test_regions_are_on_the_right_pages(built):
    store, _ = built
    reg = regions(store)
    for view in ("original", "changes", "proposed"):
        assert pages(reg, view, "A1") == [1], view
        assert pages(reg, view, "A2") == [1], view
        assert pages(reg, view, "A3") == [2], view
        assert pages(reg, view, "A4") == [1, 2], view


def test_deleted_paragraph_region_does_not_cover_the_whole_page(built):
    store, _ = built
    reg = regions(store)
    for view in ("original", "changes", "proposed"):
        assert sum(b["h"] for b in reg[view]["A3"]) < 60, view


def test_nothing_is_written_beside_the_paper(built):
    store, _ = built
    assert sorted(p.name for p in store.project_dir.iterdir()) == [".redline", "mini.tex", "mini_macros.tex"]


def test_second_build_reuses_the_compiles(built, monkeypatch):
    store, _ = built
    calls = []
    real = latex.compile_tex
    monkeypatch.setattr(latex, "compile_tex", lambda *a, **k: calls.append(a) or real(*a, **k))
    assert build_review(store).status == "ok"
    assert calls == []


def test_rejecting_a_change_puts_its_dependant_in_conflict(mini_store):
    mini_store.change("A1").status = "rejected"
    state = build_review(mini_store)
    assert state.status == "ok"
    again = ReviewStore(mini_store.folder)
    assert again.change("A4").conflict and "found 0, expected 1" in again.change("A4").conflict
    assert again.change("A2").conflict is None
    reg = regions(mini_store)
    assert "A1" not in reg["proposed"] and "A4" not in reg["proposed"]
    assert reg["proposed"]["A2"] and reg["changes"]["A3"]


def test_conflict_clears_when_the_dependency_returns(mini_store):
    mini_store.change("A1").status = "rejected"
    build_review(mini_store)
    mini_store.change("A1").status = "proposed"
    build_review(mini_store)
    assert ReviewStore(mini_store.folder).change("A4").conflict is None


def test_proposed_that_does_not_compile_fails_but_keeps_the_original(mini_store):
    mini_store.changes.append(Change("B1", "fix", "", "", [Edit("Paragraph two recalls", r"\undefinedmacro Paragraph two recalls")]))
    state = build_review(mini_store)
    assert state.status == "failed"
    assert "Undefined control sequence" in state.error
    assert state.views["original"].ok and (mini_store.build_dir / state.views["original"].pdf).exists()
    assert state.views["proposed"].ok is False


def test_broken_diff_falls_back_to_the_proposed_view(mini_store, monkeypatch):
    monkeypatch.setattr(latex, "latexdiff", lambda old, new, out: "latexdiff exploded")
    state = build_review(mini_store)
    assert state.status == "ok"
    assert state.views["changes"].fallback == "proposed"
    assert state.views["changes"].pdf == state.views["proposed"].pdf
    assert "exploded" in state.views["changes"].error
    reg = regions(mini_store)
    assert reg["changes"] == reg["proposed"]


def test_no_live_changes_reuses_the_original_pdf(mini_store):
    for c in mini_store.changes:
        c.status = "rejected"
    state = build_review(mini_store)
    assert state.status == "ok"
    assert state.views["proposed"].pdf == state.views["original"].pdf == state.views["changes"].pdf
    assert regions(mini_store) == {"original": {}, "changes": {}, "proposed": {}, "passages": {"original": {}, "changes": {}, "proposed": {}}}


def test_drift_is_reported(mini_store):
    mini_store.main.write_text(mini_store.main.read_text() + "% edited outside\n")
    assert build_review(mini_store).drift is True


class Counting:
    """Wraps latex.compile_tex: counts calls, and can fail or raise on demand."""

    def __init__(self, monkeypatch):
        self.names = []
        self.fail = set()
        self.explode = set()
        self.real = latex.compile_tex
        monkeypatch.setattr(latex, "compile_tex", self)

    def __call__(self, tex, *a, **k):
        self.names.append(tex.name)
        if tex.name in self.explode:
            raise RuntimeError("killed midway")
        if tex.name in self.fail:
            return latex.CompileResult(False, None, "! latexmk is missing", frozenset())
        return self.real(tex, *a, **k)


def test_a_failed_compile_is_not_remembered(mini_store, monkeypatch):
    """Review finding I3: a failure that had nothing to do with the text must not stick."""
    c = Counting(monkeypatch)
    c.fail = {"proposed.tex"}
    assert build_review(mini_store).status == "failed"
    c.fail = set()
    c.names.clear()
    assert build_review(mini_store).status == "ok"
    assert "proposed.tex" in c.names


def test_a_changed_input_file_triggers_a_recompile(mini_store, monkeypatch):
    """Review finding I3: the macros file, bibliography and figures are part of the document."""
    assert build_review(mini_store).status == "ok"
    c = Counting(monkeypatch)
    assert build_review(mini_store).status == "ok" and c.names == []
    macros = mini_store.project_dir / "mini_macros.tex"
    macros.write_text(macros.read_text() + "% touched\n")
    assert build_review(mini_store).status == "ok"
    assert {"original.tex", "proposed.tex", "changes.tex"} <= set(c.names)


def test_force_rebuilds_everything(mini_store, monkeypatch):
    assert build_review(mini_store).status == "ok"
    c = Counting(monkeypatch)
    assert build_review(mini_store, force=True).status == "ok"
    assert sorted(c.names) == ["changes.tex", "original.tex", "proposed.tex"]


def test_an_interrupted_compile_is_not_trusted_later(mini_store, monkeypatch):
    """Review finding M1: a build killed midway must not be served when the text returns to what it was."""
    assert build_review(mini_store).status == "ok"
    c = Counting(monkeypatch)
    mini_store.change("A2").status = "rejected"
    c.explode = {"proposed.tex"}
    with pytest.raises(RuntimeError):
        build_review(mini_store)
    mini_store.change("A2").status = "proposed"
    c.explode = set()
    c.names.clear()
    assert build_review(mini_store).status == "ok"
    assert "proposed.tex" in c.names
