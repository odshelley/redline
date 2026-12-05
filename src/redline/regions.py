"""From source lines to regions on the page."""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Sequence

from .latex import Box
from .textops import LineInfo


def diff_blocks(proposed: Sequence[str], diff: Sequence[str]) -> list[tuple[str, int, int, int, int]]:
    """Align the proposed source with latexdiff's marked-up source, line by line.

    Unchanged lines are identical in both files, so they pin the alignment and
    every marked-up block falls between two of them.
    """
    return SequenceMatcher(None, list(proposed), list(diff), autojunk=False).get_opcodes()


def map_diff_lines(proposed: Sequence[str], diff: Sequence[str]) -> list[frozenset[int]]:
    """For each line of the marked-up source, the proposed lines it stands for."""
    out: list[frozenset[int]] = [frozenset()] * len(diff)
    n = len(proposed)
    for tag, i1, i2, j1, j2 in diff_blocks(proposed, diff):
        for j in range(j1, j2):
            if tag == "equal":
                out[j] = frozenset({i1 + (j - j1)})
            elif i1 < i2:
                out[j] = frozenset(range(i1, i2))
            else:
                out[j] = frozenset(x for x in (i1 - 1, i1) if 0 <= x < n)
    return out


def diff_line_changes(proposed: Sequence[str], diff: Sequence[str], infos: Sequence[LineInfo]) -> dict[str, list[int]]:
    """Which lines of the marked-up source belong to which change (0-based).

    A line a change touched is found through the alignment. A whole-line
    deletion has no line of its own in the proposed text, only an anchor on
    the line that follows it. latexdiff prints the deleted text just before
    that line, often glued to the end of the previous paragraph, so the anchor
    takes the marked-up block that ends right above it.
    """
    ops = diff_blocks(proposed, diff)
    out: dict[str, set[int]] = {}
    equal_line: dict[int, int] = {}
    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            for k in range(i2 - i1):
                equal_line[i1 + k] = j1 + k
                for cid in infos[i1 + k].owners:
                    out.setdefault(cid, set()).add(j1 + k)
        else:
            for cid in frozenset().union(*(infos[i].owners for i in range(i1, i2))):
                out.setdefault(cid, set()).update(range(j1, j2))

    marked = [op for op in ops if op[0] != "equal" and op[4] > op[3]]
    for i, info in enumerate(infos):
        if not info.anchors:
            continue
        first_blank = i
        while first_blank > 0 and not proposed[first_blank - 1].strip():
            first_blank -= 1
        above = [op for op in marked if first_blank <= op[2] <= i]
        containing = [op for op in marked if op[1] <= i < op[2]]
        lines: set[int] = set()
        for _, _, _, j1, j2 in above or containing:
            lines.update(range(j1, j2))
        if not lines and i in equal_line:
            lines.add(equal_line[i])
        for cid in info.anchors:
            out.setdefault(cid, set()).update(lines)
    return {cid: sorted(js) for cid, js in out.items() if js}


def lines_by_change(owners_per_line: Sequence[frozenset[str]]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for i, owners in enumerate(owners_per_line):
        for cid in owners:
            out.setdefault(cid, []).append(i)
    return out


def merge_boxes(boxes: Sequence[Box], gap: float = 6.0) -> list[Box]:
    """Merge boxes on the same page that touch or sit within ``gap`` points vertically."""
    merged: list[Box] = []
    for b in sorted(boxes, key=lambda b: (b.page, b.y, b.x)):
        last = merged[-1] if merged else None
        if last and last.page == b.page and b.y <= last.y + last.h + gap:
            x0, y0 = min(last.x, b.x), min(last.y, b.y)
            x1, y1 = max(last.x + last.w, b.x + b.w), max(last.y + last.h, b.y + b.h)
            merged[-1] = Box(b.page, x0, y0, x1 - x0, y1 - y0)
        else:
            merged.append(b)
    return merged
