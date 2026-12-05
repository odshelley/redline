"""A review on disk, the per-project config and the registry of known reviews."""
from __future__ import annotations

import fcntl
import json
import os
import re
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .model import Change, Review, Scope, Thread


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def atomic_write(path: Path, data: str | bytes) -> None:
    """Write ``data`` to ``path`` through a temp file in the same directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    raw = data.encode("utf-8") if isinstance(data, str) else data
    with open(tmp, "wb") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_text(path: Path) -> str:
    """Read UTF-8 text with line endings exactly as stored."""
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def write_text(path: Path, text: str) -> None:
    atomic_write(path, text.encode("utf-8"))


COMPILERS = {"latexmk", "pdflatex", "xelatex", "lualatex", "tectonic"}


@dataclass
class ProjectConfig:
    compile: list[str] = field(default_factory=lambda: ["latexmk", "-pdf"])
    tex_search: list[str] = field(default_factory=list)
    backup_dir: str | None = None
    backup_pattern: str = "{stem}_before_{review}_{stamp}{suffix}"

    @classmethod
    def load(cls, project_dir: Path) -> "ProjectConfig":
        path = Path(project_dir) / ".redline" / "config.toml"
        if not path.exists():
            return cls()
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        known = {k: data[k] for k in ("compile", "tex_search", "backup_dir", "backup_pattern") if k in data}
        # This file sits in the paper's folder, which may come from someone else. Only a known
        # LaTeX program is accepted as the compile command, so opening a paper cannot run another.
        command = known.get("compile")
        if command is not None and not (isinstance(command, list) and command and Path(str(command[0])).name in COMPILERS):
            known.pop("compile")
        return cls(**known)


class ReviewStore:
    """One review folder: ``<project>/.redline/<review-id>/``."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.review = Review.from_dict(json.loads((self.folder / "review.json").read_text(encoding="utf-8")))
        raw = json.loads((self.folder / "changes.json").read_text(encoding="utf-8"))
        self.changes: list[Change] = [Change.from_dict(d) for d in raw]
        try:
            raw_threads = json.loads((self.folder / "threads.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw_threads = []
        self.threads: list[Thread] = [Thread.from_dict(d) for d in raw_threads]

    # -- creation -----------------------------------------------------------
    @classmethod
    def create(cls, main: Path, review_id: str, title: str, changes: list[Change], scope: Scope | None) -> "ReviewStore":
        main = Path(main).resolve()
        root = main.parent / ".redline"
        folder = root / review_id
        if folder.exists():
            raise FileExistsError(f"review folder already exists: {folder}")
        folder.mkdir(parents=True)
        # The review folder ignores itself, so git never sees it: it cannot be committed or pushed
        # (to Overleaf, say) by accident. This works in worktrees and submodules too, and touches
        # nothing of the repository.
        gitignore = root / ".gitignore"
        if not gitignore.exists() or gitignore.read_text(encoding="utf-8") != "*\n":
            gitignore.write_text("*\n", encoding="utf-8")
        review = Review(id=review_id, title=title, main=str(main), scope=scope, created=now_iso())
        atomic_write(folder / "review.json", json.dumps(review.to_dict(), indent=2, ensure_ascii=False))
        atomic_write(folder / "changes.json", json.dumps([c.to_dict() for c in changes], indent=2, ensure_ascii=False))
        atomic_write(folder / "base.tex", main.read_bytes())
        atomic_write(folder / "events.jsonl", "")
        return cls(folder)

    # -- paths --------------------------------------------------------------
    @property
    def main(self) -> Path:
        return Path(self.review.main)

    @property
    def project_dir(self) -> Path:
        return self.main.parent

    @property
    def build_dir(self) -> Path:
        return self.folder / "build"

    @property
    def config(self) -> ProjectConfig:
        return ProjectConfig.load(self.project_dir)

    # -- state --------------------------------------------------------------
    def save(self) -> None:
        atomic_write(
            self.folder / "changes.json",
            json.dumps([c.to_dict() for c in self.changes], indent=2, ensure_ascii=False),
        )

    def save_threads(self) -> None:
        atomic_write(
            self.folder / "threads.json",
            json.dumps([t.to_dict() for t in self.threads], indent=2, ensure_ascii=False),
        )

    def thread(self, tid: str) -> Thread:
        for t in self.threads:
            if t.id == tid:
                return t
        raise KeyError(tid)

    def change(self, cid: str) -> Change:
        for c in self.changes:
            if c.id == cid:
                return c
        raise KeyError(cid)

    def base_text(self) -> str:
        return read_text(self.folder / "base.tex")

    def set_base(self, text: str) -> None:
        write_text(self.folder / "base.tex", text)

    def source_text(self) -> str:
        """The official source file, re-read from disk."""
        return read_text(self.main)

    def log(self, event: dict) -> None:
        line = json.dumps({"time": now_iso(), **event}, ensure_ascii=False)
        with open(self.folder / "events.jsonl", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


# -- registry ---------------------------------------------------------------
def home() -> Path:
    return Path(os.environ.get("REDLINE_HOME") or Path.home() / ".redline")


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "review"


def _registry_file() -> dict[str, str]:
    path = home() / "registry.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def registry() -> dict[str, str]:
    """Known reviews that can be read right now, as ``{key: folder}``.

    A review whose folder is not visible (an unmounted disk, say) is left out
    but stays registered, so it is back as soon as the folder is.
    """
    return {k: v for k, v in _registry_file().items() if (Path(v) / "review.json").exists()}


def unregister(key: str) -> bool:
    reg = _registry_file()
    if key not in reg:
        return False
    del reg[key]
    atomic_write(home() / "registry.json", json.dumps(reg, indent=2))
    return True


def register(folder: Path) -> str:
    folder = Path(folder).resolve()
    reg = _registry_file()
    for key, value in reg.items():
        if Path(value) == folder:
            return key
    project = folder.parent.parent.name
    stem = f"{_slug(project)}--{_slug(folder.name)}"
    key, n = stem, 1
    while key in reg:
        n += 1
        key = f"{stem}-{n}"
    reg[key] = str(folder)
    atomic_write(home() / "registry.json", json.dumps(reg, indent=2))
    return key


class ServerRunning(RuntimeError):
    """Another process holds the writer lock."""


@contextmanager
def server_lock():
    """The single-writer lock. The server holds it for its whole life; a command that
    writes review state without a server takes it for the duration of the write."""
    home().mkdir(parents=True, exist_ok=True)
    fh = open(home() / "server.lock", "a+")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ServerRunning("a Redline server is already running") from None
        yield
    finally:
        fh.close()  # closing releases the lock
