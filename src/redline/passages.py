"""Passages: places in the document a comment is anchored to, changed or not.

A passage remembers the text that was selected and a 0-based line of the
review's base text. The base line survives rebuilds (every view is derived
from the base) and is moved when changes are applied.

Everything here reads the *built* files (the three sources in the build
folder and ``lines.json``), never the changes as they are at this instant:
the PDF a selection was made in is the built one.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import build
from .model import Thread
from .regions import map_diff_lines
from .store import ReviewStore, read_text
from .textops import ApplyResult

VIEWS = build.VIEWS


def view_source(store: ReviewStore, view: str) -> tuple[Path, Path] | None:
    """The PDF a view currently shows and the source it was compiled from."""
    v = build.load_state(store).views.get(view)
    if v is None or not v.pdf:
        return None
    pdf = store.build_dir / v.pdf
    return pdf, store.build_dir / f"{pdf.parent.name}.tex"


def built(store: ReviewStore) -> dict | None:
    """The record of the last finished build, if it still describes the review's base text."""
    try:
        info = json.loads((store.build_dir / "lines.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if info.get("base_sha") == build._sha(store.base_text()) else None


def _diff_map(store: ReviewStore) -> list[frozenset[int]]:
    bd = store.build_dir
    return map_diff_lines(read_text(bd / "proposed.tex").split("\n"), read_text(bd / "changes.tex").split("\n"))


def to_base_line(store: ReviewStore, view: str, line: int) -> int | None:
    """A 1-based line of the source behind ``view`` as a 0-based line of the base text."""
    info, found = built(store), view_source(store, view)
    if info is None or found is None:
        return None
    kind = found[1].stem  # original | proposed | changes: what the view really shows
    index = line - 1
    if kind == "original":
        return index if 0 <= index < store.base_text().count("\n") + 1 else None
    if kind == "changes":
        mapped = _diff_map(store)
        if not 0 <= index < len(mapped) or not mapped[index]:
            return None
        index = min(mapped[index])
    proposed = info["proposed"]
    if not 0 <= index < len(proposed) or not proposed[index]:
        return None
    return min(proposed[index])


def find_by_quote(base_text: str, quote: str) -> int | None:
    """The one base line that contains the start of the quoted text, if there is exactly one."""
    lines = [" ".join(line.split()) for line in base_text.split("\n")]
    words = quote.split()
    for n in (8, 6, 4, 3):
        for start in (0, 1):  # a selection often begins inside a word
            piece = words[start : start + n]
            if len(piece) < n:
                continue
            needle = " ".join(piece)
            hits = [i for i, line in enumerate(lines) if needle in line]
            if len(hits) == 1:
                return hits[0]
    return None


def locate(store: ReviewStore, wanted: dict[str, int]) -> dict[str, dict]:
    """Paragraph-level boxes in each built view for the given ``{thread id: base line}``."""
    out: dict[str, dict] = {v: {} for v in VIEWS}
    info = built(store)
    if not wanted or info is None:
        return out
    proposed = info["proposed"]
    in_proposed = {tid: [i for i, base in enumerate(proposed) if line in base] for tid, line in wanted.items()}
    diff_map = None
    for view in VIEWS:
        found = view_source(store, view)
        if found is None:
            continue
        pdf, tex = found
        kind = tex.stem
        if kind == "original":
            lines = {tid: [line] for tid, line in wanted.items()}
        elif kind == "proposed":
            lines = in_proposed
        else:
            if diff_map is None:
                diff_map = _diff_map(store)
            lines = {tid: [j for j, mapped in enumerate(diff_map) if mapped & set(prop)] for tid, prop in in_proposed.items()}
        out[view] = build.regions_for_lines(tex, pdf, lines, read_text(tex).split("\n"))
    return out


def passage_of(thread: Thread) -> dict | None:
    return thread.anchor.get("passage")


def remap(threads: list[Thread], result: ApplyResult) -> None:
    """After an apply: move each passage to the line of the new text that derives from its old line."""
    new_lines = result.text.split("\n")
    for thread in threads:
        p = passage_of(thread)
        if p is None or p.get("detached") or p.get("base_line") is None:
            continue
        hits = [i for i, info in enumerate(result.lines) if p["base_line"] in info.base_lines]
        if hits:
            p["base_line"], p["line_text"] = hits[0], new_lines[hits[0]]
        else:
            p["detached"], p["detached_reason"] = True, "the text it was attached to was removed when changes were applied"


def relocate(threads: list[Thread], new_base: str) -> None:
    """After the source changed outside: find each passage's line again by its text."""
    lines = new_base.split("\n")
    for thread in threads:
        p = passage_of(thread)
        if p is None or p.get("base_line") is None:
            continue
        text = p.get("line_text") or ""
        hits = [i for i, line in enumerate(lines) if line == text] if text.strip() else []
        if hits:
            p["base_line"] = min(hits, key=lambda i: abs(i - p["base_line"]))
            p["detached"] = False
            p.pop("detached_reason", None)
        else:
            p["detached"], p["detached_reason"] = True, "its paragraph was changed outside Redline"
