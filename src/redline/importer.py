"""Load a list of proposed changes from a file."""
from __future__ import annotations

import json
import runpy
from pathlib import Path

from .model import Change, Edit

REGEX_PREFIX = "REGEX:"


def _edit(raw) -> Edit:
    if isinstance(raw, dict):
        return Edit.from_dict(raw)
    old, new = raw[0], raw[1]
    count = int(raw[2]) if len(raw) > 2 else 1
    if old.startswith(REGEX_PREFIX):
        return Edit(old[len(REGEX_PREFIX):], new, count, regex=True)
    return Edit(old, new, count)


def load_changes(path: Path) -> list[Change]:
    """``.json``: a list of change objects. ``.py``: a script that defines ``CHANGES``
    (the format of the hand-written review files, with tuple edits)."""
    path = Path(path)
    if path.suffix == ".py":
        raw = runpy.run_path(str(path))["CHANGES"]
    else:
        raw = json.loads(path.read_text(encoding="utf-8"))
    changes = []
    for d in raw:
        d = dict(d)
        d["edits"] = [_edit(e).__dict__ for e in d.get("edits", [])]
        changes.append(Change.from_dict(d))
    ids = [c.id for c in changes]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ValueError(f"duplicate change ids: {', '.join(dupes)}")
    return changes
