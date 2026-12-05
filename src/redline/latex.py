"""Thin wrappers around latexmk, latexdiff and synctex."""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Box:
    """A rectangle on a PDF page, in PDF points from the top-left corner."""

    page: int
    x: float
    y: float
    w: float
    h: float

    def to_dict(self) -> dict:
        return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in asdict(self).items()}


@dataclass
class CompileResult:
    ok: bool
    pdf: Path | None
    log_excerpt: str
    undefined: frozenset[str]
    #: files outside the build directory this compile read, as {path: [mtime_ns, size]}
    deps: dict = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.deps is None:
            self.deps = {}


_UNDEFINED = re.compile(r"(?:Reference|Citation) `([^']+)'.*?undefined")


def _env(search: list[Path]) -> dict:
    env = dict(os.environ)
    paths = ".:" + "".join(f"{Path(d)}//:" for d in search)
    for var in ("TEXINPUTS", "BIBINPUTS", "BSTINPUTS"):
        env[var] = paths  # the trailing colon keeps the default search path
    env["max_print_line"] = "10000"  # no hard wraps in the log, so keys can be parsed
    return env


_QUOTED = re.compile(r'^\s*"([^"]+)"')


def dependencies(tex: Path, search: list[Path]) -> dict:
    """The input files a compile read from the search directories: macros, bibliography, figures.

    Taken from latexmk's own record (and the ``.fls`` list). Files inside the
    build directory are left out; only the paper's own files are of interest.
    """
    outdir = tex.parent / tex.stem
    names: set[str] = set()
    fdb = outdir / f"{tex.stem}.fdb_latexmk"
    if fdb.exists():
        for line in fdb.read_text(errors="replace").splitlines():
            m = _QUOTED.match(line)
            if m:
                names.add(m.group(1))
    fls = outdir / f"{tex.stem}.fls"
    if fls.exists():
        for line in fls.read_text(errors="replace").splitlines():
            if line.startswith("INPUT "):
                names.add(line[6:])
    build = tex.parent.resolve()
    roots = [Path(d).resolve() for d in search]
    deps = {}
    for name in names:
        path = Path(name)
        path = (tex.parent / path).resolve() if not path.is_absolute() else path.resolve()
        if build == path or build in path.parents:
            continue
        if not any(root == path.parent or root in path.parents for root in roots):
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if path.is_file():
            deps[str(path)] = [st.st_mtime_ns, st.st_size]
    return deps


def deps_unchanged(deps: dict | None) -> bool:
    for name, (mtime, size) in (deps or {}).items():
        try:
            st = os.stat(name)
        except OSError:
            return False
        if st.st_mtime_ns != mtime or st.st_size != size:
            return False
    return True


def _excerpt(log: str, fallback: str) -> str:
    lines = log.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("!"):
            return "\n".join(lines[i : i + 6])
    return "\n".join(fallback.splitlines()[-15:])


def compile_tex(tex: Path, search: list[Path], command: list[str], timeout: int = 600) -> CompileResult:
    """Compile ``tex`` into ``<dir>/<stem>/<stem>.pdf`` with SyncTeX on.

    Runs in the file's own directory, so nothing is written next to the paper
    as long as ``tex`` is a scratch copy. ``search`` directories are searched
    recursively for inputs, figures and bibliography files.
    """
    tex = Path(tex)
    outdir = tex.parent / tex.stem
    args = [*command, "-synctex=1", "-interaction=nonstopmode", "-halt-on-error", f"-outdir={tex.stem}", tex.name]
    try:
        proc = subprocess.run(args, cwd=tex.parent, env=_env(search), capture_output=True, text=True, errors="replace", timeout=timeout)
        output, code = proc.stdout + proc.stderr, proc.returncode
    except subprocess.TimeoutExpired:
        output, code = f"compile timed out after {timeout} s", 1
    except FileNotFoundError as exc:
        output, code = f"cannot run {command[0]}: {exc}", 1
    log_path = outdir / f"{tex.stem}.log"
    log = log_path.read_text(errors="replace") if log_path.exists() else ""
    pdf = outdir / f"{tex.stem}.pdf"
    ok = code == 0 and pdf.exists()
    return CompileResult(
        ok=ok,
        pdf=pdf if ok else None,
        log_excerpt="" if ok else _excerpt(log, output),
        undefined=frozenset(_UNDEFINED.findall(log)),
        deps=dependencies(tex, search) if ok else {},
    )


def latexdiff(old: Path, new: Path, out: Path) -> str | None:
    """Write the marked-up difference of two sources. Returns an error text, or None."""
    try:
        proc = subprocess.run(["latexdiff", str(old), str(new)], capture_output=True, timeout=300)
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        return f"latexdiff failed: {exc}"
    if proc.returncode != 0 or not proc.stdout.strip():
        return proc.stderr.decode("utf-8", "replace").strip() or "latexdiff produced no output"
    Path(out).write_bytes(proc.stdout)
    return None


def line_boxes(pdf: Path, tex: Path, line: int) -> list[Box]:
    """Where a source line (1-based) lands in the PDF: the typeset boxes that contain it."""
    tex, pdf = Path(tex), Path(pdf)
    rel = os.path.relpath(pdf, tex.parent)
    proc = subprocess.run(
        ["synctex", "view", "-i", f"{line}:0:{tex.name}", "-o", rel],
        cwd=tex.parent, capture_output=True, text=True, errors="replace",
    )
    boxes, cur = set(), {}
    for raw in proc.stdout.splitlines():
        key, _, value = raw.partition(":")
        if key in ("Page", "h", "v", "W", "H"):
            try:
                cur[key] = float(value)
            except ValueError:
                continue
            if key == "H":
                if len(cur) == 5 and cur["W"] > 0 and cur["H"] > 0:
                    boxes.add(Box(int(cur["Page"]), cur["h"], cur["v"] - cur["H"], cur["W"], cur["H"]))
                cur = {}
    return sorted(boxes, key=lambda b: (b.page, b.y, b.x))


def source_line(pdf: Path, tex: Path, page: int, x: float, y: float) -> int | None:
    """The source line (1-based) behind a point of a PDF page, in points from the top-left.

    None when SyncTeX places the point in another file (a package, the bibliography) or nowhere.
    """
    tex, pdf = Path(tex), Path(pdf)
    rel = os.path.relpath(pdf, tex.parent)
    proc = subprocess.run(
        ["synctex", "edit", "-o", f"{page}:{x:.2f}:{y:.2f}:{rel}"],
        cwd=tex.parent, capture_output=True, text=True, errors="replace",
    )
    name, line = None, None
    for raw in proc.stdout.splitlines():
        if raw.startswith("Input:") and name is None:
            name = os.path.basename(raw[6:])
        elif raw.startswith("Line:") and line is None:
            try:
                line = int(raw[5:])
            except ValueError:
                pass
    return line if name == tex.name and line and line > 0 else None


def _group(text: str, start: int) -> tuple[str, int] | None:
    """The brace group opening at ``text[start]``: its content and the index after it."""
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    for i in range(start, len(text)):
        c = text[i]
        if c == "\\":
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i], i + 1
    return None


def labels(aux: Path) -> dict[str, dict]:
    """``{label: {"number": "2.10", "page": 7}}`` from a compile's ``.aux`` file."""
    try:
        text = Path(aux).read_text(errors="replace")
    except OSError:
        return {}
    out: dict[str, dict] = {}
    for line in text.splitlines():
        if not line.startswith("\\newlabel{"):
            continue
        name = _group(line, len("\\newlabel"))
        if name is None or "@" in name[0]:
            continue
        outer = _group(line, name[1])
        if outer is None:
            continue
        number = _group(outer[0], 0)
        page = _group(outer[0], number[1]) if number else None
        if not number or not page or not page[0].strip().isdigit():
            continue
        shown = re.sub(r"\\[A-Za-z]+\s*|[{}]", "", number[0]).strip()
        out[name[0]] = {"number": shown, "page": int(page[0])}
    return out
