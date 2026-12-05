from redline.latex import Box
from redline.regions import lines_by_change, map_diff_lines, merge_boxes


def test_equal_lines_map_one_to_one():
    proposed = ["a", "b", "c"]
    diff = ["%pre", "a", "b", "c"]
    assert map_diff_lines(proposed, diff) == [frozenset({0}), frozenset({0}), frozenset({1}), frozenset({2})]


def test_replaced_block_maps_to_its_proposed_lines():
    proposed = ["a", "new b", "c"]
    diff = ["a", r"\DIFdel{old}", r"\DIFadd{new} b", "c"]
    m = map_diff_lines(proposed, diff)
    assert m[0] == {0} and m[3] == {2}
    assert m[1] == {1} and m[2] == {1}


def test_deletion_only_block_maps_to_the_neighbours():
    proposed = ["a", "c"]
    diff = ["a", r"\DIFdel{b}", "", "c"]
    m = map_diff_lines(proposed, diff)
    assert m[1] == {0, 1} and m[2] == {0, 1}


def test_deletion_block_at_the_very_start_is_clipped():
    m = map_diff_lines(["a"], ["x", "a"])
    assert m[0] == {0}


def test_merge_boxes_joins_close_lines_only():
    boxes = [Box(1, 90, 100, 400, 10), Box(1, 90, 113, 400, 10), Box(1, 90, 163, 300, 10), Box(2, 90, 100, 400, 10)]
    merged = merge_boxes(boxes)
    assert merged == [Box(1, 90, 100, 400, 23), Box(1, 90, 163, 300, 10), Box(2, 90, 100, 400, 10)]


def test_merge_boxes_covers_inner_boxes():
    merged = merge_boxes([Box(1, 90, 100, 400, 10), Box(1, 200, 102, 30, 6)])
    assert merged == [Box(1, 90, 100, 400, 10)]


def test_lines_by_change():
    owners = [frozenset(), frozenset({"A"}), frozenset({"A", "B"}), frozenset()]
    assert lines_by_change(owners) == {"A": [1, 2], "B": [2]}


def test_diff_line_changes_uses_owners_and_anchors():
    from redline.regions import diff_line_changes
    from redline.textops import LineInfo

    def li(owners=(), anchors=()):
        return LineInfo(frozenset(), frozenset(owners), frozenset(anchors))

    proposed = ["intro", "edited by A", "kept", "after deletion", "tail"]
    infos = [li(), li(owners={"A"}), li(), li(anchors={"B"}), li()]
    diff = ["%pre", "intro", r"\DIFdel{was} edited by A", "kept", r"\DIFdel{gone para}", "", "after deletion", "tail"]
    assert diff_line_changes(proposed, diff, infos) == {"A": [2], "B": [4, 5]}


def test_deletion_glued_to_the_previous_paragraph_is_still_found():
    """latexdiff attaches a deleted paragraph to the end of the paragraph before it."""
    from redline.regions import diff_line_changes
    from redline.textops import LineInfo

    blank = LineInfo(frozenset(), frozenset(), frozenset())
    proposed = ["Paragraph four.", "", "Paragraph six."]
    infos = [blank, blank, LineInfo(frozenset(), frozenset(), frozenset({"B"}))]
    diff = [r"Paragraph four\DIFdelbegin \DIFdel{.", "}%DIFDELCMD < ", "", r"\DIFdel{Paragraph five}\DIFdelend .", "", "Paragraph six."]
    lines = diff_line_changes(proposed, diff, infos)
    assert set(lines) == {"B"}
    assert 3 in lines["B"] and 5 not in lines["B"]


def test_anchor_with_no_marked_up_block_falls_back_to_its_own_line():
    from redline.regions import diff_line_changes
    from redline.textops import LineInfo

    blank = LineInfo(frozenset(), frozenset(), frozenset())
    infos = [blank, LineInfo(frozenset(), frozenset(), frozenset({"B"}))]
    assert diff_line_changes(["a", "b"], ["a", "b"], infos) == {"B": [1]}
