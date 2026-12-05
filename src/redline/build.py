"""Build the three views of a review and locate every change in each of them."""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import latex
from .model import LIVE
from .regions import diff_line_changes, lines_by_change, merge_boxes
from .store import ReviewStore, atomic_write, read_text, write_text
from .textops import ScopeError, apply_changes

VIEWS = ("original", "changes", "proposed")


@dataclass
class ViewState:
    ok: bool
    pdf: str | None = None  # relative to the build directory
    error: str | None = None
    fallback: str | None = None  # name of the view shown instead


@dataclass
class BuildState:
    status: str = "idle"  # idle | running | ok | failed
    build_id: str = ""
    views: dict[str, ViewState] = field(default_factory=dict)
    error: str | None = None
    drift: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "BuildState":
        views = {k: ViewState(**v) for k, v in d.get("views", {}).items()}
        return cls(d.get("status", "idle"), d.get("build_id", ""), views, d.get("error"), bool(d.get("drift", False)))


def _sha(*parts: str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_state(store: ReviewStore) -> BuildState:
    data = _read_json(store.build_dir / "state.json")
    return BuildState.from_dict(data) if data else BuildState()


def save_state(store: ReviewStore, state: BuildState) -> None:
    atomic_write(store.build_dir / "state.json", json.dumps(state.to_dict(), indent=2))


def search_path(store: ReviewStore) -> list[Path]:
    extra = [(store.project_dir / p).resolve() for p in store.config.tex_search]
    return [store.project_dir, *extra]


def _write_if_changed(path: Path, text: str) -> None:
    if not path.exists() or read_text(path) != text:
        write_text(path, text)


def _regions(tex: Path, pdf: Path, lines: dict[str, list[int]], source_lines: list[str]) -> dict[str, list[dict]]:
    """Page boxes for each change, from its 0-based source lines."""
    wanted: dict[str, list[int]] = {}
    for cid, idx in lines.items():
        idx = sorted(set(i for i in idx if 0 <= i < len(source_lines)))
        visible = [i for i in idx if source_lines[i].strip()]
        if visible or idx:
            wanted[cid] = visible or idx
    every = sorted({i for idx in wanted.values() for i in idx})
    with ThreadPoolExecutor(max_workers=8) as pool:
        boxes = dict(zip(every, pool.map(lambda i: latex.line_boxes(pdf, tex, i + 1), every)))
    out = {}
    for cid, idx in wanted.items():
        merged = merge_boxes([b for i in idx for b in boxes[i]])
        if merged:
            out[cid] = [b.to_dict() for b in merged]
    return out


def _fresh(meta: dict, wanted_hash: str) -> bool:
    """A stored compile result can be reused: same text, it succeeded, and no input file changed."""
    return meta.get("hash") == wanted_hash and bool(meta.get("ok")) and latex.deps_unchanged(meta.get("deps"))


def _original_result(base_hash: str, r) -> dict:
    return {"hash": base_hash, "ok": r.ok, "error": r.log_excerpt or None, "undefined": sorted(r.undefined), "deps": r.deps}


def original_meta(store: ReviewStore) -> dict:
    """Compile result of the original (base) text, compiling it first if it is out of date."""
    bd = store.build_dir
    bd.mkdir(parents=True, exist_ok=True)
    base = store.base_text()
    meta = _read_json(bd / "original.json")
    if not _fresh(meta, _sha(base)):
        (bd / "original.json").unlink(missing_ok=True)
        _write_if_changed(bd / "original.tex", base)
        r = latex.compile_tex(bd / "original.tex", search_path(store), store.config.compile)
        meta = _original_result(_sha(base), r)
        atomic_write(bd / "original.json", json.dumps(meta, indent=2))
    return meta


def adopt_original(store: ReviewStore, staged_tex: Path, text: str, undefined: list[str]) -> None:
    """Make an already compiled copy of ``text`` (``<dir>/original.tex`` with its
    ``original/`` output beside it) the build of the Original view."""
    import shutil

    bd = store.build_dir
    shutil.rmtree(bd / "original", ignore_errors=True)
    shutil.move(str(staged_tex.parent / "original"), str(bd / "original"))
    shutil.move(str(staged_tex), str(bd / "original.tex"))
    deps = latex.dependencies(bd / "original.tex", search_path(store))
    meta = {"hash": _sha(text), "ok": True, "error": None, "undefined": sorted(undefined), "deps": deps}
    atomic_write(bd / "original.json", json.dumps(meta, indent=2))


regions_for_lines = _regions


def build_review(store: ReviewStore, force: bool = False) -> BuildState:
    """Rebuild whatever is out of date and store each change's conflict. Synchronous.

    ``force`` recompiles everything, whatever was built before.
    """
    state, conflicts = build_views(store, force=force)
    for c in store.changes:
        c.conflict = conflicts.get(c.id) if c.status in LIVE else None
    store.save()
    return state


def build_views(store: ReviewStore, force: bool = False) -> tuple[BuildState, dict[str, str]]:
    """Build the three PDFs and the regions for the changes as ``store`` holds them.

    Returns the build state and ``{change id: why it does not match}``. Does not
    modify the changes, so it can run on a snapshot while decisions carry on.
    """
    bd = store.build_dir
    bd.mkdir(parents=True, exist_ok=True)
    base = store.base_text()
    drift = store.source_text() != base
    live = [c for c in store.changes if c.status in LIVE]
    try:
        result = apply_changes(base, live, store.review.scope)
    except ScopeError as exc:
        state = BuildState("failed", "", {}, f"{exc}. The review's scope markers are not in the source.", drift)
        save_state(store, state)
        return state, {}

    proposed = result.text
    # While this runs, the previous PDFs stay on offer.
    state = BuildState("running", _sha(base, proposed)[:12], load_state(store).views, None, drift)
    save_state(store, state)

    search, command = search_path(store), store.config.compile
    orig_tex, prop_tex, diff_tex = bd / "original.tex", bd / "proposed.tex", bd / "changes.tex"
    orig_meta, prop_meta = _read_json(bd / "original.json"), _read_json(bd / "proposed.json")
    base_hash, prop_hash = _sha(base), _sha(base, proposed)
    same_text = proposed == base

    # A stored result is reused only if the text and every input file are unchanged and it
    # succeeded. Its record is removed before compiling, so an interrupted compile is never trusted.
    need_original = force or not _fresh(orig_meta, base_hash)
    pm_ok = bool(prop_meta.get("proposed", {}).get("ok")) and bool(prop_meta.get("changes", {}).get("ok"))
    need_proposed = not same_text and (
        force or need_original or prop_meta.get("hash") != prop_hash or not pm_ok or not latex.deps_unchanged(prop_meta.get("deps"))
    )
    if need_original:
        (bd / "original.json").unlink(missing_ok=True)
    if need_proposed:
        (bd / "proposed.json").unlink(missing_ok=True)

    jobs = {}
    diff_error = None
    with ThreadPoolExecutor(max_workers=3) as pool:
        if need_original:
            _write_if_changed(orig_tex, base)
            jobs["original"] = pool.submit(latex.compile_tex, orig_tex, search, command)
        if need_proposed:
            _write_if_changed(orig_tex, base)
            _write_if_changed(prop_tex, proposed)
            jobs["proposed"] = pool.submit(latex.compile_tex, prop_tex, search, command)
            diff_error = latex.latexdiff(orig_tex, prop_tex, diff_tex)
            if diff_error is None:
                jobs["changes"] = pool.submit(latex.compile_tex, diff_tex, search, command)
        done = {name: job.result() for name, job in jobs.items()}

    if "original" in done:
        orig_meta = _original_result(base_hash, done["original"])
        atomic_write(bd / "original.json", json.dumps(orig_meta, indent=2))
    if "proposed" in done:
        p, c = done["proposed"], done.get("changes")
        prop_meta = {
            "hash": prop_hash,
            "proposed": {"ok": p.ok, "error": p.log_excerpt or None},
            "changes": {"ok": bool(c and c.ok), "error": diff_error or (c.log_excerpt if c else None) or None},
            "deps": {**p.deps, **(c.deps if c else {})},
        }
        atomic_write(bd / "proposed.json", json.dumps(prop_meta, indent=2))

    views = {"original": ViewState(bool(orig_meta.get("ok")), "original/original.pdf" if orig_meta.get("ok") else None, orig_meta.get("error"))}
    regions: dict[str, dict] = {v: {} for v in VIEWS}
    base_lines, prop_lines = base.split("\n"), proposed.split("\n")

    if same_text:
        views["proposed"] = ViewState(views["original"].ok, views["original"].pdf, views["original"].error)
        views["changes"] = ViewState(views["original"].ok, views["original"].pdf, views["original"].error)
    else:
        pm, cm = prop_meta.get("proposed", {}), prop_meta.get("changes", {})
        views["proposed"] = ViewState(bool(pm.get("ok")), "proposed/proposed.pdf" if pm.get("ok") else None, pm.get("error"))
        if cm.get("ok"):
            views["changes"] = ViewState(True, "changes/changes.pdf")
        elif pm.get("ok"):
            views["changes"] = ViewState(False, views["proposed"].pdf, cm.get("error") or "the marked-up version did not compile", "proposed")
        else:
            views["changes"] = ViewState(False, None, cm.get("error"))

        if views["original"].ok:
            touched = {cid: sorted(lines) for cid, lines in result.base_touched.items()}
            regions["original"] = _regions(orig_tex, bd / views["original"].pdf, touched, base_lines)
        if views["proposed"].ok:
            owned = lines_by_change([li.owners for li in result.lines])
            anchored = lines_by_change([li.anchors for li in result.lines])
            lines = {cid: owned.get(cid) or anchored.get(cid, []) for cid in result.applied}
            regions["proposed"] = _regions(prop_tex, bd / views["proposed"].pdf, lines, prop_lines)
        if views["changes"].ok:
            diff_lines = read_text(diff_tex).split("\n")
            lines = diff_line_changes(prop_lines, diff_lines, result.lines)
            regions["changes"] = _regions(diff_tex, bd / views["changes"].pdf, lines, diff_lines)
        elif views["changes"].fallback:
            regions["changes"] = regions["proposed"]


    state.views = views
    if not views["original"].ok:
        state.status, state.error = "failed", "The original does not compile.\n" + (views["original"].error or "")
    elif not views["proposed"].ok:
        state.status, state.error = "failed", "The proposed text does not compile.\n" + (views["proposed"].error or "")
    else:
        state.status = "ok"
    # For every line of the proposed text, the base lines it derives from. With the build id,
    # this is what lets a place in any of these PDFs be traced to the base text later.
    atomic_write(bd / "lines.json", json.dumps({"build_id": state.build_id, "base_sha": base_hash, "proposed": [sorted(info.base_lines) for info in result.lines]}))
    save_state(store, state)
    from . import passages

    wanted = {t.id: passages.passage_of(t)["base_line"] for t in store.threads
              if passages.passage_of(t) and not passages.passage_of(t).get("detached") and passages.passage_of(t).get("base_line") is not None}
    regions["passages"] = passages.locate(store, wanted)
    atomic_write(bd / "regions.json", json.dumps(regions, indent=1))
    return state, dict(result.conflicts)
