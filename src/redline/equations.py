"""Where a labelled equation is typeset, so the app can show it when a reference is hovered.

An equation's label sits inside a display-math environment. The lines strictly inside that
environment are located in the PDF with synctex, and the largest group of boxes they give
is the display itself, equation number included. The line holding ``\\begin`` is left out
because synctex maps it to the end of the paragraph before.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import latex
from .regions import merge_boxes
from .store import read_text

MATH_ENVS = "equation|align|alignat|gather|multline|flalign|eqnarray"
BEGIN_RE = re.compile(r"\\begin\{(" + MATH_ENVS + r")\*?\}")
END_RE = re.compile(r"\\end\{(" + MATH_ENVS + r")\*?\}")
# Lines this far from the label without finding the environment's ends mean it is not in one.
MAX_SPAN = 80


def environment_lines(text: str, label: str) -> tuple[int, int] | None:
    """The 1-based source lines of the display-math environment holding ``\\label{label}``.

    Returns the first and last line to locate in the PDF, or None if the label is not in a
    display-math environment.
    """
    lines = text.split("\n")
    needle = "\\label{" + label + "}"
    at = next((i for i, line in enumerate(lines) if needle in line and not line.lstrip().startswith("%")), None)
    if at is None:
        return None
    start = None
    for i in range(at, max(-1, at - MAX_SPAN), -1):
        if END_RE.search(lines[i]) and i != at:
            return None  # an environment closes between the label and any opening
        if BEGIN_RE.search(lines[i]):
            start = i
            break
    if start is None:
        return None
    end = None
    for i in range(at, min(len(lines), at + MAX_SPAN)):
        if END_RE.search(lines[i]):
            end = i
            break
    if end is None:
        return None
    first, last = start + 1, end - 1
    if first > last:  # the whole environment is on one or two lines
        first, last = start, end
    elif start == at:
        first = start
    return first + 1, last + 1


def equation_box(pdf: Path, tex: Path, label: str) -> latex.Box | None:
    """The box around the typeset display holding ``label``, or None if it is not an equation."""
    span = environment_lines(read_text(tex), label)
    if span is None:
        return None
    boxes: list[latex.Box] = []
    for n in range(span[0], span[1] + 1):
        boxes.extend(latex.line_boxes(pdf, tex, n))
    groups = merge_boxes(boxes)
    if not groups:
        return None
    return max(groups, key=lambda b: b.w * b.h)


def anchors(aux: Path) -> dict[str, str]:
    """``{hyperref anchor: label}`` from a compile's ``.aux``, such as ``equation.25 -> eq:main``.

    The PDF's links name their target by anchor, so this is how a link in the PDF is
    traced back to the label it points at.
    """
    try:
        text = Path(aux).read_text(errors="replace")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.startswith("\\newlabel{"):
            continue
        name = latex._group(line, len("\\newlabel"))
        if name is None or "@" in name[0]:
            continue
        outer = latex._group(line, name[1])
        if outer is None:
            continue
        fields, i = [], 0
        while len(fields) < 4:
            g = latex._group(outer[0], i)
            if g is None:
                break
            fields.append(g[0])
            i = g[1]
        if len(fields) == 4 and fields[3].strip():
            out.setdefault(fields[3].strip(), name[0])
    return out
