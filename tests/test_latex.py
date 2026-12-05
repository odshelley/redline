import shutil
import subprocess

import pytest

from redline import latex

pytestmark = pytest.mark.latex


def line_of(tex, needle):
    for n, line in enumerate(tex.read_text().split("\n"), 1):
        if needle in line:
            return n
    raise AssertionError(needle)


@pytest.fixture
def scratch(tmp_path, mini_project):
    """A build directory (with a space in its name) holding a copy of the paper as doc.tex."""
    build = tmp_path / "build dir"
    build.mkdir()
    shutil.copy(mini_project, build / "doc.tex")
    return build / "doc.tex"


def compile_(tex, mini_project):
    return latex.compile_tex(tex, [mini_project.parent], ["latexmk", "-pdf"])


def test_compiles_through_the_search_path(scratch, mini_project):
    before = sorted(p.name for p in mini_project.parent.iterdir())
    result = compile_(scratch, mini_project)
    assert result.ok, result.log_excerpt
    assert result.pdf == scratch.parent / "doc" / "doc.pdf" and result.pdf.exists()
    info = subprocess.run(["pdfinfo", str(result.pdf)], capture_output=True, text=True).stdout
    assert "Pages:           2" in info
    assert result.undefined == frozenset()
    assert sorted(p.name for p in mini_project.parent.iterdir()) == before


def test_error_gives_log_excerpt(scratch, mini_project):
    scratch.write_text(scratch.read_text().replace("Paragraph two", r"\undefinedmacro Paragraph two"))
    result = compile_(scratch, mini_project)
    assert result.ok is False and result.pdf is None
    assert "Undefined control sequence" in result.log_excerpt
    assert "undefinedmacro" in result.log_excerpt


def test_undefined_reference_and_citation_are_reported(scratch, mini_project):
    scratch.write_text(scratch.read_text().replace("Paragraph two", r"See \ref{nope} and \cite{nokey}. Paragraph two"))
    result = compile_(scratch, mini_project)
    assert result.ok
    assert {"nope", "nokey"} <= result.undefined


def test_latexdiff_marks_additions(scratch, tmp_path):
    new = scratch.with_name("new.tex")
    new.write_text(scratch.read_text().replace("holds almost surely", "holds pathwise"))
    out = scratch.with_name("diff.tex")
    assert latex.latexdiff(scratch, new, out) is None
    text = out.read_text()
    assert r"\DIFadd" in text and r"\DIFdel" in text


def test_latexdiff_failure_writes_nothing(scratch):
    out = scratch.with_name("diff.tex")
    error = latex.latexdiff(scratch, scratch.with_name("missing.tex"), out)
    assert error and not out.exists()


def test_line_boxes_find_the_paragraphs(scratch, mini_project):
    result = compile_(scratch, mini_project)
    one = latex.line_boxes(result.pdf, scratch, line_of(scratch, "Paragraph one"))
    assert one and all(b.page == 1 for b in one)
    widest = max(one, key=lambda b: b.w)
    assert 0 < widest.x < 300 and widest.w > 100
    assert all(b.w > 0 and b.h > 0 for b in one)
    four = latex.line_boxes(result.pdf, scratch, line_of(scratch, "Paragraph four"))
    assert four and all(b.page == 2 for b in four)
    # y is the top edge, measured from the top of the page
    six = latex.line_boxes(result.pdf, scratch, line_of(scratch, "Paragraph six"))
    assert min(b.y for b in four) < min(b.y for b in six)
