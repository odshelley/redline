import pytest

from redline.model import Change, Edit, Scope
from redline.textops import ScopeError, apply_changes


def ch(cid, *edits):
    return Change(id=cid, kind="fix", where="", why="", edits=list(edits))


def test_exact_replace():
    r = apply_changes("alpha beta gamma\n", [ch("A", Edit("beta", "BETA"))])
    assert r.text == "alpha BETA gamma\n"
    assert r.applied == ["A"]
    assert r.conflicts == {}


def test_count_mismatch_is_conflict():
    r = apply_changes("x old y old z\n", [ch("A", Edit("old", "new"))])
    assert r.text == "x old y old z\n"
    assert r.applied == []
    assert "found 2, expected 1" in r.conflicts["A"]


def test_change_is_atomic():
    r = apply_changes("one two\n", [ch("A", Edit("one", "1"), Edit("missing", "x"))])
    assert r.text == "one two\n"
    assert "A" in r.conflicts


def test_edits_are_sequential():
    r = apply_changes("one two\n", [ch("A", Edit("one", "uno"), Edit("uno two", "done"))])
    assert r.text == "done\n"


def test_regex_with_count():
    base = r"a random-bridge and \cite{goria_random-bridges} and random-bridge." + "\n"
    r = apply_changes(base, [ch("A", Edit(r"(?<!goria_)random-bridge", r"random \1 bridge", 2, regex=True))])
    assert r.text == r"a random \1 bridge and \cite{goria_random-bridges} and random \1 bridge." + "\n"


def test_regex_count_mismatch_is_conflict():
    r = apply_changes("ab ab ab\n", [ch("A", Edit("ab", "x", 2, regex=True))])
    assert r.text == "ab ab ab\n"
    assert "found 3, expected 2" in r.conflicts["A"]


def test_scope_limits_match_and_count():
    base = "pre old\n[S]\nin old\n[E]\npost old\n"
    r = apply_changes(base, [ch("A", Edit("old", "new"))], Scope("[S]", "[E]"))
    assert r.text == "pre old\n[S]\nin new\n[E]\npost old\n"
    assert r.applied == ["A"]


def test_missing_scope_marker_raises():
    with pytest.raises(ScopeError):
        apply_changes("text\n", [], Scope("[S]", "[E]"))


def test_order_dependence():
    a = ch("A", Edit("first", "second"))
    b = ch("B", Edit("second", "third"))
    alone = apply_changes("first\n", [b])
    assert "B" in alone.conflicts and alone.text == "first\n"
    both = apply_changes("first\n", [a, b])
    assert both.applied == ["A", "B"] and both.text == "third\n"


def test_conflicting_change_is_skipped_and_later_ones_still_apply():
    r = apply_changes("one two\n", [ch("A", Edit("nope", "x")), ch("B", Edit("two", "2"))])
    assert r.applied == ["B"] and list(r.conflicts) == ["A"] and r.text == "one 2\n"


def test_line_ownership_single_line():
    base = "l0\nl1\nl2 old\nl3\nl4"
    r = apply_changes(base, [ch("A", Edit("old", "new"))])
    assert len(r.lines) == 5
    assert r.lines[2].owners == {"A"} and r.lines[2].base_lines == {2}
    for i in (0, 1, 3, 4):
        assert r.lines[i].owners == frozenset() and r.lines[i].base_lines == {i}
        assert r.lines[i].anchors == frozenset()


def test_line_ownership_insert_lines():
    base = "l0\nl1 old\nl2\n"
    r = apply_changes(base, [ch("A", Edit("old", "new\n\nextra"))])
    assert r.text == "l0\nl1 new\n\nextra\nl2\n"
    for i in (1, 2, 3):
        assert r.lines[i].owners == {"A"} and r.lines[i].base_lines == {1}
    assert r.lines[4].owners == frozenset() and r.lines[4].base_lines == {2}
    assert len(r.lines) == len(r.text.split("\n"))


def test_deleting_whole_lines_owns_nothing_and_leaves_an_anchor():
    base = "Para four.\n\nPara five.\n\nPara six.\n"
    r = apply_changes(base, [ch("A", Edit("Para five.\n\n", ""))])
    assert r.text == "Para four.\n\nPara six.\n"
    assert len(r.lines) == len(r.text.split("\n"))
    assert [i for i, li in enumerate(r.lines) if "A" in li.owners] == []
    assert [i for i, li in enumerate(r.lines) if "A" in li.anchors] == [2]
    assert r.lines[2].base_lines == {4}
    assert r.base_touched["A"] == {2, 3}


def test_inserting_whole_lines_leaves_the_following_line_alone():
    base = "one\ntwo\nthree\n"
    r = apply_changes(base, [ch("A", Edit("two\n", "two\nnew para\n"))])
    assert r.text == "one\ntwo\nnew para\nthree\n"
    assert [i for i, li in enumerate(r.lines) if "A" in li.owners] == [1, 2]
    assert r.lines[3].owners == frozenset() and r.lines[3].base_lines == {2}
    assert r.base_touched["A"] == {1}


def test_joining_lines_owns_the_joined_line():
    r = apply_changes("ab\ncd\n", [ch("A", Edit("b\n", ""))])
    assert r.text == "acd\n"
    assert r.lines[0].owners == {"A"} and r.lines[0].base_lines == {0, 1}
    assert r.base_touched["A"] == {0, 1}


def test_base_touched_for_plain_edits():
    r = apply_changes("l0\nl1 old\nl2\n", [ch("A", Edit("old", "new")), ch("B", Edit("l2", "L2"))])
    assert r.base_touched == {"A": {1}, "B": {2}}


def test_two_changes_same_line():
    r = apply_changes("aa bb\n", [ch("A", Edit("aa", "AA")), ch("B", Edit("bb", "BB"))])
    assert r.lines[0].owners == {"A", "B"}


def test_ownership_survives_later_line_shifts():
    base = "top old\nmid\nbot old2\n"
    r = apply_changes(base, [ch("A", Edit("old2", "new2")), ch("B", Edit("top old", "top\nnew\nlines"))])
    assert r.text == "top\nnew\nlines\nmid\nbot new2\n"
    assert r.lines[4].owners == {"A"} and r.lines[4].base_lines == {2}
    assert all(r.lines[i].owners == {"B"} for i in (0, 1, 2))


def test_crlf_and_no_final_newline_preserved():
    r = apply_changes("a\r\nb old\r\nc", [ch("A", Edit("old", "new"))])
    assert r.text == "a\r\nb new\r\nc"


def test_conflict_leaves_ownership_untouched():
    r = apply_changes("one two\n", [ch("A", Edit("one", "1"), Edit("missing", "x"))])
    assert r.lines[0].owners == frozenset()
