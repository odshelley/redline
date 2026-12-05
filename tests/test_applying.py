import json
import os
import re

import pytest

from redline import latex
from redline.applying import apply_approved, preview_apply
from redline.build import build_review
from redline.model import Change, Edit
from redline.store import ReviewStore
from redline.textops import apply_changes


def approve(store, *ids):
    for cid in ids:
        store.change(cid).status = "approved"
    store.save()


def test_preview_all_approved(mini_store):
    approve(mini_store, "A1", "A2", "A3", "A4")
    p = preview_apply(mini_store)
    assert p.applicable == ["A1", "A2", "A3", "A4"] and p.blocked == [] and p.drift is False


def test_preview_names_the_undecided_change_a_blocked_one_depends_on(mini_store):
    approve(mini_store, "A2", "A4")
    p = preview_apply(mini_store)
    assert p.applicable == ["A2"]
    assert [(b.id, b.depends_on) for b in p.blocked] == [("A4", ["A1"])]
    assert "found 0, expected 1" in p.blocked[0].reason


def test_preview_reports_drift(mini_store):
    approve(mini_store, "A1")
    mini_store.main.write_text(mini_store.main.read_text() + "% edited\n")
    p = preview_apply(mini_store)
    assert p.drift is True and p.applicable == [] and p.blocked == []


@pytest.mark.latex
def test_apply_writes_exactly_the_approved_changes(mini_store):
    approve(mini_store, "A1", "A2", "A3")
    old = mini_store.main.read_bytes()
    expected = apply_changes(mini_store.base_text(), [mini_store.change(c) for c in ("A1", "A2", "A3")], mini_store.review.scope).text
    out = apply_approved(mini_store, ["A1", "A2", "A3"])
    assert out.ok and out.applied == ["A1", "A2", "A3"] and out.error is None
    assert mini_store.main.read_text() == expected
    assert "holds pathwise." in expected and "Paragraph five" not in expected
    backup = mini_store.folder / "backups"
    files = list(backup.iterdir())
    assert len(files) == 1 and str(files[0]) == out.backup
    assert re.fullmatch(r"mini_before_r1_\d{8}-\d{6}\.tex", files[0].name)
    assert files[0].read_bytes() == old
    again = ReviewStore(mini_store.folder)
    assert [c.status for c in again.changes] == ["applied", "applied", "applied", "proposed"]
    assert again.change("A1").applied["backup"] == out.backup
    assert again.base_text() == expected
    events = [json.loads(line) for line in (mini_store.folder / "events.jsonl").read_text().splitlines()]
    assert events[-1]["type"] == "applied" and events[-1]["changes"] == ["A1", "A2", "A3"]


@pytest.mark.latex
def test_after_apply_the_new_original_needs_no_recompile_and_the_rest_carries_on(mini_store, monkeypatch):
    approve(mini_store, "A1")
    assert apply_approved(mini_store, ["A1"]).ok
    calls = []
    real = latex.compile_tex
    monkeypatch.setattr(latex, "compile_tex", lambda tex, *a, **k: calls.append(tex.name) or real(tex, *a, **k))
    state = build_review(mini_store)
    assert state.status == "ok"
    assert "original.tex" not in calls
    reg = json.loads((mini_store.build_dir / "regions.json").read_text())
    assert set(reg["original"]) == {"A2", "A3", "A4"} == set(reg["changes"])
    assert all(reg["original"][c] for c in reg["original"])
    assert not any(c.conflict for c in ReviewStore(mini_store.folder).changes)


@pytest.mark.latex
def test_apply_marks_the_build_out_of_date(mini_store):
    from redline.build import load_state

    assert build_review(mini_store).status == "ok"
    approve(mini_store, "A1")
    assert apply_approved(mini_store, ["A1"]).ok
    state = load_state(mini_store)
    assert state.status == "idle"  # whoever opens the review next rebuilds it
    assert state.views["original"].ok  # and has the previous PDFs meanwhile


@pytest.mark.latex
def test_backup_location_and_name_follow_the_config(mini_store):
    (mini_store.project_dir / ".redline" / "config.toml").write_text(
        'backup_dir = "notes"\nbackup_pattern = "backup_{stem}_before_{review}_{stamp}{suffix}"\n'
    )
    approve(mini_store, "A1")
    out = apply_approved(mini_store, ["A1"])
    assert out.ok
    names = [p.name for p in (mini_store.project_dir / "notes").iterdir()]
    assert len(names) == 1 and re.fullmatch(r"backup_mini_before_r1_\d{8}-\d{6}\.tex", names[0])


@pytest.mark.latex
def test_result_that_does_not_compile_changes_nothing(mini_store):
    mini_store.changes.append(Change("B1", "fix", "", "", [Edit("Paragraph two recalls", r"\undefinedmacro Paragraph two recalls")], status="approved"))
    mini_store.save()
    old = mini_store.main.read_bytes()
    out = apply_approved(mini_store, ["B1"])
    assert out.ok is False and "Undefined control sequence" in out.error
    assert mini_store.main.read_bytes() == old
    assert not (mini_store.folder / "backups").exists()
    assert ReviewStore(mini_store.folder).change("B1").status == "approved"


@pytest.mark.latex
def test_new_undefined_reference_is_refused(mini_store):
    mini_store.changes.append(Change("B2", "fix", "", "", [Edit("Paragraph two recalls", r"By \ref{nope}, paragraph two recalls")], status="approved"))
    mini_store.save()
    old = mini_store.main.read_bytes()
    out = apply_approved(mini_store, ["B2"])
    assert out.ok is False and "nope" in out.error
    assert mini_store.main.read_bytes() == old


def test_apply_refuses_when_the_source_changed(mini_store):
    approve(mini_store, "A1")
    mini_store.main.write_text(mini_store.main.read_text() + "% edited\n")
    out = apply_approved(mini_store, ["A1"])
    assert out.ok is False and "changed" in out.error and out.backup is None


def test_apply_refuses_ids_that_are_not_approved(mini_store):
    approve(mini_store, "A1")
    old = mini_store.main.read_bytes()
    out = apply_approved(mini_store, ["A1", "A2"])
    assert out.ok is False and "A2" in out.error
    assert mini_store.main.read_bytes() == old


def test_apply_refuses_a_change_that_does_not_match(mini_store):
    approve(mini_store, "A4")
    out = apply_approved(mini_store, ["A4"])
    assert out.ok is False and "A4" in out.error


@pytest.mark.latex
def test_crlf_source_keeps_its_line_endings_and_mode(mini_project, mini_changes):
    from conftest import MINI_SCOPE

    mini_project.write_bytes(mini_project.read_bytes().replace(b"\n", b"\r\n"))
    os.chmod(mini_project, 0o640)
    store = ReviewStore.create(mini_project, "crlf", "CRLF", mini_changes, MINI_SCOPE)
    approve(store, "A1")
    out = apply_approved(store, ["A1"])
    assert out.ok, out.error
    data = mini_project.read_bytes()
    assert b"holds pathwise." in data
    assert data.count(b"\r\n") == data.count(b"\n") > 10
    assert (os.stat(mini_project).st_mode & 0o777) == 0o640


def plain_store(tmp_path, text, changes):
    """A review of a plain text file: enough for the checks that run before any compile."""
    main = tmp_path / "plain" / "x.tex"
    main.parent.mkdir()
    main.write_text(text)
    return ReviewStore.create(main, "r", "Plain", changes, None)


def test_change_that_would_land_on_other_text_is_held_back(tmp_path):
    """Review finding I1: with A undecided, B would hit a different paragraph from the one the views mark."""
    text = "the kernel is nice.\n\nSecond paragraph.\n\nThird.\n"
    a = Change("A", "fix", "", "", [Edit("the kernel is nice.", "the density is nice."), Edit("Second paragraph.", "Second paragraph with the kernel.")])
    b = Change("B", "fix", "", "", [Edit("the kernel", "the transition kernel")], status="approved")
    store = plain_store(tmp_path, text, [a, b])
    p = preview_apply(store)
    assert p.applicable == []
    assert [(x.id, x.depends_on) for x in p.blocked] == [("B", ["A"])]
    assert "marked" in p.blocked[0].reason
    out = apply_approved(store, ["B"])
    assert out.ok is False and "B" in out.error
    assert store.main.read_text() == text


def test_change_in_conflict_in_the_views_cannot_be_applied(tmp_path):
    """Review finding I1: a change the views cannot show must not be written, even if it matches the bare source."""
    text = "First.\n\nThird.\n"
    a = Change("A", "fix", "", "", [Edit("Third.", "Third, rewritten.")])
    c = Change("C", "fix", "", "", [Edit("Third.", "3.")], status="approved")
    store = plain_store(tmp_path, text, [a, c])
    p = preview_apply(store)
    assert p.applicable == []
    assert [(x.id, x.depends_on) for x in p.blocked] == [("C", ["A"])]
    assert apply_approved(store, ["C"]).ok is False
    assert store.main.read_text() == text


def test_blocked_by_a_rejected_change_names_it(tmp_path):
    """Review finding M6, fixed with I1: the dependency is named when it was rejected, too."""
    text = "one two\n"
    a = Change("A", "fix", "", "", [Edit("one", "uno")], status="rejected")
    b = Change("B", "fix", "", "", [Edit("uno two", "done")], status="approved")
    store = plain_store(tmp_path, text, [a, b])
    p = preview_apply(store)
    assert p.applicable == [] and p.blocked[0].id == "B"


@pytest.mark.latex
def test_bookkeeping_is_saved_even_if_adopting_the_build_fails(mini_store, monkeypatch):
    """Review finding M2: once the file is written, the review must say so whatever happens next."""
    from redline import applying

    def boom(*a, **k):
        raise OSError("disk hiccup")

    monkeypatch.setattr(applying, "adopt_original", boom)
    approve(mini_store, "A1")
    out = apply_approved(mini_store, ["A1"])
    assert out.ok and out.applied == ["A1"]
    again = ReviewStore(mini_store.folder)
    assert again.change("A1").status == "applied"
    assert again.base_text() == again.source_text()
    assert build_review(again).status == "ok"  # the stale original build is not trusted
