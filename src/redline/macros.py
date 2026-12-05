"""Extract a paper's macro definitions as a KaTeX macro map.

Ported from the latex-viewer skill. Handles ``\\def``, ``\\newcommand`` and
``\\DeclareMathOperator``; bodies that are text-mode LaTeX KaTeX cannot parse
are skipped.
"""
from __future__ import annotations

import re
from pathlib import Path

TEXT_MODE_HAZARDS = re.compile(r"\\['`\"^~=.]|\\xspace|\\ensuremath\{\\text")
DEF_RE = re.compile(r"\\def\s*\\([A-Za-z]+|.)((?:#\d)*)\s*\{")
NEWCMD_RE = re.compile(r"\\(?:re)?newcommand\*?\s*\{?\s*\\([A-Za-z]+|.)\s*\}?\s*(?:\[(\d+)\])?(?:\[[^\]]*\])?\s*\{")
DECLARE_OP_RE = re.compile(r"\\DeclareMathOperator\s*(\*?)\s*\{\s*\\([A-Za-z]+)\s*\}\s*\{")
INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")


def _match_brace(text: str, open_idx: int):
    depth, i = 0, open_idx
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i + 1
        i += 1
    return None, len(text)


def _strip_comments(text: str) -> str:
    return re.sub(r"(?<!\\)%.*", "", text)


def parse(text: str) -> dict[str, str]:
    text = _strip_comments(text)
    out: dict[str, str] = {}
    for regex, is_newcmd in ((DEF_RE, False), (NEWCMD_RE, True)):
        for m in regex.finditer(text):
            body, _ = _match_brace(text, m.end() - 1)
            if body is None:
                continue
            body = body.strip()
            if not body or TEXT_MODE_HAZARDS.search(body):
                continue
            arity = int(m.group(2) or 0) if is_newcmd else len(m.group(2)) // 2
            if arity and not re.search(r"#\d", body):
                continue
            out["\\" + m.group(1)] = body
    for m in DECLARE_OP_RE.finditer(text):
        body, _ = _match_brace(text, m.end() - 1)
        if body and body.strip():
            out["\\" + m.group(2)] = "\\operatorname" + m.group(1) + "{" + body.strip() + "}"
    return out


def extract(paths: list[Path], max_bytes: int = 400_000) -> dict[str, str]:
    """Merge macros from every readable path; later paths win."""
    macros: dict[str, str] = {}
    for path in paths:
        try:
            macros.update(parse(Path(path).read_text(errors="replace")[:max_bytes]))
        except OSError:
            continue
    return macros


def for_paper(main_text: str, project_dir: Path) -> dict[str, str]:
    """Macros defined in the paper's preamble and in the files it inputs from its own directory."""
    preamble = main_text.split(r"\begin{document}")[0]
    macros: dict[str, str] = {}
    for name in INPUT_RE.findall(_strip_comments(preamble)):
        for candidate in (project_dir / name, project_dir / f"{name}.tex"):
            if candidate.is_file():
                macros.update(extract([candidate]))
                break
    macros.update(parse(preamble))
    return macros
