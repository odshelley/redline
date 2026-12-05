"""Apply approved changes to the official source: exact match, compile check, backup, write."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import latex, passages
from .build import BuildState, adopt_original, load_state, original_meta, save_state, search_path
from .model import LIVE
from .store import ReviewStore, atomic_write, now_iso, write_text
from .textops import apply_changes

DRIFT = "The source file has changed since this review was built. Rebase the review first."


@dataclass
class Blocked:
    id: str
    reason: str
    depends_on: list[str] = field(default_factory=list)


@dataclass
class ApplyPreview:
    applicable: list[str]
    blocked: list[Blocked]
    drift: bool


@dataclass
class ApplyOutcome:
    ok: bool
    applied: list[str] = field(default_factory=list)
    backup: str | None = None
    error: str | None = None


def _plan(store: ReviewStore, source: str, ids: list[str] | None = None):
    """Which approved changes can be written now, and which are held back and why.

    A change may be written only if, without the undecided changes, it matches
    the source AND lands on the same lines the three views mark for it. The
    views show every live change applied; a change that would hit other text
    once the undecided ones are left out is held back.
    """
    scope = store.review.scope
    chosen = [c for c in store.changes if c.status == "approved" and (ids is None or c.id in ids)]
    full = apply_changes(source, [c for c in store.changes if c.status in LIVE], scope)
    reasons: dict[str, str] = {}
    touched: dict[str, frozenset[int]] = {}
    while True:
        partial = apply_changes(source, chosen, scope)
        for cid, why in partial.conflicts.items():
            reasons.setdefault(cid, why)
        misplaced = None
        for cid in partial.applied:
            if cid not in full.applied:
                misplaced = (cid, "is in conflict in the document shown, so it has no marked place: " + full.conflicts.get(cid, ""))
            elif not partial.base_touched[cid] <= full.base_touched[cid]:
                misplaced = (cid, "without the undecided changes it would change text other than the text marked for it")
            if misplaced:
                break
        if misplaced is None:
            break
        reasons[misplaced[0]] = misplaced[1]
        touched[misplaced[0]] = partial.base_touched[misplaced[0]]
        chosen = [c for c in chosen if c.id != misplaced[0]]

    blocked = []
    not_applied = [c for c in store.changes if c.status in ("proposed", "rejected")]
    for c in store.changes:
        if c.id not in reasons:
            continue
        lines = set(touched.get(c.id, ())) | set(full.base_touched.get(c.id, ()))
        shared = set()
        for info in full.lines:
            if c.id in info.owners:
                shared |= info.owners
        depends = [o.id for o in not_applied if o.id != c.id and (o.id in shared or lines & set(full.base_touched.get(o.id, ())))]
        blocked.append(Blocked(c.id, reasons[c.id], depends))
    return partial, blocked


def preview_apply(store: ReviewStore) -> ApplyPreview:
    """What "Apply approved" would do right now. Writes nothing."""
    source = store.source_text()
    if source != store.base_text():
        return ApplyPreview([], [], True)
    partial, blocked = _plan(store, source)
    return ApplyPreview(partial.applied, blocked, False)


def _backup_path(store: ReviewStore) -> Path:
    cfg = store.config
    folder = (store.project_dir / cfg.backup_dir) if cfg.backup_dir else store.folder / "backups"
    name = cfg.backup_pattern.format(
        stem=store.main.stem, suffix=store.main.suffix, review=store.review.id,
        stamp=datetime.now().strftime("%Y%m%d-%H%M%S"),
    )
    path, n = folder / name, 1
    while path.exists():
        n += 1
        path = folder / f"{Path(name).stem}-{n}{Path(name).suffix}"
    return path


def apply_approved(store: ReviewStore, ids: list[str]) -> ApplyOutcome:
    """Apply the approved changes named in ``ids``. Either everything named goes in, or nothing is written."""
    source_bytes = store.main.read_bytes()
    source = store.source_text()
    if source != store.base_text():
        return ApplyOutcome(False, error=DRIFT)

    by_id = {c.id: c for c in store.changes}
    bad = [i for i in ids if i not in by_id or by_id[i].status != "approved"]
    if bad:
        return ApplyOutcome(False, error=f"not approved, so not applied: {', '.join(bad)}")
    chosen = [c for c in store.changes if c.id in set(ids)]
    if not chosen:
        return ApplyOutcome(False, error="nothing to apply")
    result, blocked = _plan(store, source, ids)
    if blocked:
        detail = "; ".join(f"{b.id} ({b.reason})" for b in blocked)
        return ApplyOutcome(False, error=f"held back, so nothing was written: {detail}")

    # Check the result compiles before touching the official file.
    before = original_meta(store)
    stage = store.build_dir / "next"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    staged = stage / "original.tex"
    write_text(staged, result.text)
    compiled = latex.compile_tex(staged, search_path(store), store.config.compile)
    if not compiled.ok:
        return ApplyOutcome(False, error="The result does not compile, so nothing was written.\n" + compiled.log_excerpt)
    new_undefined = sorted(compiled.undefined - set(before.get("undefined", [])))
    if new_undefined:
        return ApplyOutcome(False, error="The result has new undefined references or citations, so nothing was written: " + ", ".join(new_undefined))

    if store.main.read_bytes() != source_bytes:
        return ApplyOutcome(False, error="The source file changed while the result was being checked. Nothing was written.")

    backup = _backup_path(store)
    atomic_write(backup, source_bytes)
    store.log({"type": "applying", "changes": [c.id for c in chosen], "backup": str(backup)})
    mode = os.stat(store.main).st_mode & 0o7777
    write_text(store.main, result.text)
    os.chmod(store.main, mode)

    # The file is written. Record that first; everything after is housekeeping.
    stamp = now_iso()
    for c in chosen:
        c.status, c.conflict = "applied", None
        c.applied = {"backup": str(backup), "time": stamp}
    store.save()
    passages.remap(store.threads, result)
    store.save_threads()
    store.set_base(result.text)
    store.log({"type": "applied", "changes": [c.id for c in chosen], "backup": str(backup)})
    try:
        adopt_original(store, staged, result.text, sorted(compiled.undefined))
    except Exception:  # best effort: without it the Original view is simply recompiled
        (store.build_dir / "original.json").unlink(missing_ok=True)
    shutil.rmtree(stage, ignore_errors=True)
    save_state(store, BuildState("idle", "", load_state(store).views))  # the views are now out of date
    return ApplyOutcome(True, [c.id for c in chosen], str(backup), None)
