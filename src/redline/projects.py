"""Find the LaTeX papers in the user's project folders."""
from __future__ import annotations

import os
from pathlib import Path

SKIP = {
    "node_modules", "venv", "env", "__pycache__", "build", "dist", "site-packages", "data", "datasets",
    "outputs", "output", "runs", "wandb", "checkpoints", "logs", "target", "tmp", "cache",
}
DEPTH = 3
PER_PROJECT = 40


def is_paper(path: Path) -> bool:
    """A LaTeX document, not a file of macros or a fragment."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096).decode("utf-8", "replace")
    except OSError:
        return False
    return any(line.lstrip().startswith("\\documentclass") for line in head.splitlines())


def _papers(project: Path) -> list[Path]:
    found: list[Path] = []
    base = len(project.parts)
    for folder, dirs, files in os.walk(project):
        depth = len(Path(folder).parts) - base
        dirs[:] = [] if depth >= DEPTH else sorted(d for d in dirs if not d.startswith(".") and d.lower() not in SKIP and not (Path(folder) / d).is_symlink())
        for name in files:
            if name.endswith(".tex") and not name.startswith("."):
                path = Path(folder) / name
                if not path.is_symlink() and is_paper(path):  # a link could lead out of the project folders; those are not opened
                    found.append(path)
    return found


def scan(roots: list[str]) -> list[dict]:
    """Projects (the folders directly under each root) that contain papers, newest paper first in each."""
    out = []
    for root in roots:
        top = Path(root).expanduser()
        try:
            projects = sorted(p for p in top.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
        except OSError:
            continue
        for project in projects:
            papers = []
            for path in _papers(project):
                try:
                    modified = path.stat().st_mtime
                except OSError:
                    continue
                papers.append({"path": str(path), "name": path.name, "where": str(path.relative_to(project)), "modified": modified})
            if papers:
                papers.sort(key=lambda p: -p["modified"])
                out.append({"project": project.name, "dir": str(project), "papers": papers[:PER_PROJECT], "more": max(0, len(papers) - PER_PROJECT)})
    return out


def under_roots(path: Path, roots: list[str]) -> bool:
    path = path.resolve()
    for root in roots:
        top = Path(root).expanduser().resolve()
        if top == path or top in path.parents:
            return True
    return False
