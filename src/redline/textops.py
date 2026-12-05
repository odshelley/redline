"""Exact application of changes to a text, tracking which lines each change owns.

The semantics equal the hand-written apply scripts this replaces: a change is a
list of edits applied one after the other; each edit must match a stated number
of times inside the scope, and then every match is replaced. A change whose
edits do not all match is left out entirely.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Sequence

from .model import Change, Scope


class ScopeError(ValueError):
    """A scope marker is missing from the text."""


@dataclass(frozen=True)
class LineInfo:
    #: 0-based indexes of the base lines this line derives from.
    base_lines: frozenset[int]
    #: ids of the changes that touched this line.
    owners: frozenset[str]
    #: ids of the changes that deleted whole lines just above this line, which
    #: itself is untouched. Used to place a region for a pure deletion.
    anchors: frozenset[str] = frozenset()


@dataclass
class ApplyResult:
    text: str
    lines: list[LineInfo]
    applied: list[str]
    conflicts: dict[str, str]
    #: for each applied change, the 0-based base lines it modified or removed.
    base_touched: dict[str, frozenset[int]]


def _spans(edit, sec: str) -> list[tuple[int, int]]:
    if edit.regex:
        return [m.span() for m in re.finditer(edit.old, sec)]
    out, pos = [], 0
    while True:
        k = sec.find(edit.old, pos)
        if k < 0:
            return out
        out.append((k, k + len(edit.old)))
        pos = k + len(edit.old)


def apply_changes(base: str, changes: Sequence[Change], scope: Scope | None = None) -> ApplyResult:
    """Apply ``changes`` in order to ``base``. The caller chooses which changes to pass."""
    if scope is not None:
        a = base.find(scope.start)
        b = base.find(scope.end)
        if a < 0 or b < 0 or b < a:
            raise ScopeError("scope marker not found in the text")
    else:
        a, b = 0, len(base)

    text = base
    lines = [LineInfo(frozenset({i}), frozenset()) for i in range(base.count("\n") + 1)]
    applied: list[str] = []
    conflicts: dict[str, str] = {}
    base_touched: dict[str, frozenset[int]] = {}

    for change in changes:
        t, ls, end = text, list(lines), b
        touched: set[int] = set()
        problem = None
        for k, edit in enumerate(change.edits, 1):
            if not edit.old:
                problem = f"edit {k}: empty text to match"
                break
            try:
                spans = _spans(edit, t[a:end])
            except re.error as exc:
                problem = f"edit {k}: bad pattern: {exc}"
                break
            if len(spans) != edit.count:
                problem = f"edit {k}: found {len(spans)}, expected {edit.count}: {edit.old[:70]!r}"
                break
            starts = [0]
            for m in re.finditer("\n", t):
                starts.append(m.end())
            # Last match first, so offsets and line indexes before it stay valid.
            for s, e in reversed(spans):
                s, e = s + a, e + a
                i = bisect_right(starts, s) - 1
                j = bisect_right(starts, e) - 1
                new = edit.new
                # The match ends exactly where line j begins and the replacement
                # ends a line too: line j itself is not touched.
                keep_last = j > i and e == starts[j] and (new.endswith("\n") or (new == "" and s == starts[i]))
                last = j - 1 if keep_last else j
                span = ls[i : last + 1]
                base_union = frozenset().union(*(x.base_lines for x in span))
                merged = LineInfo(
                    base_union,
                    frozenset().union(*(x.owners for x in span)) | {change.id},
                    frozenset().union(*(x.anchors for x in span)),
                )
                touched |= base_union
                count = new.count("\n") + (0 if keep_last else 1)
                ls[i : last + 1] = [merged] * count
                if count == 0:
                    nxt = ls[i]
                    ls[i] = LineInfo(nxt.base_lines, nxt.owners, nxt.anchors | merged.anchors | {change.id})
                t = t[:s] + edit.new + t[e:]
                end += len(edit.new) - (e - s)
        if problem is None:
            text, lines, b = t, ls, end
            applied.append(change.id)
            base_touched[change.id] = frozenset(touched)
        else:
            conflicts[change.id] = problem

    return ApplyResult(text=text, lines=lines, applied=applied, conflicts=conflicts, base_touched=base_touched)
