"""Answer comments with a Claude run when no Claude session is listening.

Each run is a separate, unattended ``claude -p`` in the paper's folder, started
in Claude Code's restricted mode with three read-only tools and nothing else:

* no shell, no editing tools, no web, no skills, no MCP servers;
* the user's, the project's and the folder's settings files are ignored, so
  nothing a folder contains (hooks, allow rules, skills) can widen the run;
* the file tools are confined to the paper's folder.

The run cannot act at all. It reads, and returns its answers as data in a fixed
shape. Redline then posts them itself, through the same checks as everything
else, and only into the review the comments came from. A run can therefore
reply, revise the change under discussion or propose a new change, all of which
the user sees and decides on. It cannot apply, approve, withdraw or delete.

A paper keeps one continuing conversation across runs, through a session id
that later runs resume.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import appconfig
from .model import LIVE
from .store import atomic_write, now_iso, write_text
from .textops import apply_changes

#: The only tools a run has. All three only read, and only inside the paper's folder.
TOOLS = "Read,Grep,Glob"

_EDIT = {"type": "object", "properties": {"old": {"type": "string"}, "new": {"type": "string"}, "count": {"type": "integer"}, "regex": {"type": "boolean"}}, "required": ["old", "new"]}
#: What a run hands back. There is no field for applying, approving, withdrawing or deleting.
SCHEMA = {
    "type": "object",
    "properties": {
        "replies": {"type": "array", "items": {"type": "object", "properties": {
            "thread": {"type": "string"}, "answers": {"type": "string"}, "text": {"type": "string"}}, "required": ["thread", "answers", "text"]}},
        "revisions": {"type": "array", "items": {"type": "object", "properties": {
            "change": {"type": "string"}, "edits": {"type": "array", "items": _EDIT}, "why": {"type": "string"}, "note": {"type": "string"}}, "required": ["change", "edits"]}},
        "proposals": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "kind": {"type": "string"}, "where": {"type": "string"}, "why": {"type": "string"},
            "edits": {"type": "array", "items": _EDIT}, "note": {"type": "string"}}, "required": ["id", "where", "why", "edits"]}},
    },
    "required": ["replies"],
}

PREAMBLE = """You are answering comments the user left in Redline, the app in which he reviews a LaTeX paper with you. \
This run is unattended: nobody can answer a question or approve anything while it lasts.

You can read files in this folder and nothing else. You cannot run commands or change any file. \
You answer by filling in the structured result; Redline posts what you return. \
Nothing you return can apply a change to the paper: only the user does that, in the app.

For each item below, give one entry in `replies`:
- `thread`: the thread id shown in the item;
- `answers`: the id of the last message of his that you read there (shown as "answer to");
- `text`: your reply, in Markdown with LaTeX ($...$). Keep it as short as a good spoken answer. \
\\ref{label} and \\eqref{label} become links into his PDF, so cite results by their labels.

If his comment on a change asks for that change to be different, also give an entry in `revisions`: \
`change` (its id), `edits` (a list of {old, new}; `old` must match, exactly and once, the text in the file named in the item as "text this change must match"), \
optionally `why`, and `note` (one sentence saying what changed). The change then goes back to undecided, and your reply should say so.

If his comment asks for an edit somewhere else in the paper, give an entry in `proposals`: a new `id` (for example C19, not one already used), \
`kind`, `where`, `why`, `edits` (their `old` must match, exactly and once, the text in the file named below as "proposed text"), and `note`. Say in your reply that it is there for him to decide.

Do not revise or propose unless he asked for the text to change. A question gets an answer, not an edit. \
Messages marked "note" are his own notes: context, not questions. \
If something needs a decision that is his, or work you cannot do by reading, say so plainly in your reply instead of guessing. \
Follow this project's writing rules for any text you propose: clear, short sentences, the same words or fewer, and for his papers no em dashes and few semicolons or colons.
"""


@dataclass
class RunResult:
    ok: bool
    text: str
    structured: dict | None = None
    raw: dict | None = None


def build_command(cfg: appconfig.AppConfig, session: str, resume: bool) -> list[str]:
    """The Claude command line for one run. The prompt goes in on standard input."""
    command = [
        *cfg.claude, "-p",
        "--restricted",               # no code-running tools; settings files of the user, project and folder ignored; file tools confined to the folder
        "--tools", TOOLS,             # the only tools that exist for the run
        "--disable-slash-commands",   # no skills
        "--strict-mcp-config",        # no MCP servers
        "--permission-mode", "dontAsk",
        "--json-schema", json.dumps(SCHEMA),
        "--output-format", "json",
        "--max-budget-usd", f"{cfg.budget:g}",
    ]
    command += ["--resume", session] if resume else ["--session-id", session]
    if cfg.model:
        command += ["--model", cfg.model]
    return command


def run_claude(command: list[str], cwd: Path, prompt: str, timeout: int = 900) -> RunResult:
    """Run Claude to completion and return what it handed back."""
    env = {**os.environ, "REDLINE_UNATTENDED": "1"}  # the redline command refuses to apply or manage anything under this, should it ever be reached
    try:
        proc = subprocess.run(command, cwd=cwd, env=env, input=prompt, capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return RunResult(False, f"the run did not finish within {timeout // 60} minutes")
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return RunResult(False, (proc.stderr or proc.stdout or "no output").strip()[-600:])
    ok = proc.returncode == 0 and not data.get("is_error")
    structured = data.get("structured_output") if isinstance(data.get("structured_output"), dict) else None
    return RunResult(ok, str(data.get("result", ""))[:4000], structured, data)


def _item_text(item: dict) -> str:
    """The item as shown to a session, without the commands a session would use."""
    lines = []
    for line in item["text"].splitlines():
        if line.startswith("This is the user's comment"):
            break
        lines.append(line)
    return "\n".join(lines)


def prompt_for(key: str, items: list[dict], files: dict[str, str], feedback: list[str] | None = None, context: str = "") -> str:
    parts = [PREAMBLE]
    if context.strip():
        parts.append("Notes from the session that set this review up:\n" + context.strip() + "\n")
    parts.append(f"Proposed text (the paper with every undecided and approved change in it): {files['proposed']}\n")
    if feedback:
        parts.append("Your previous attempt was not posted, because:\n" + "\n".join(f"- {f}" for f in feedback) + "\nCorrect that and answer again.\n")
    parts.append("Items:\n")
    for item in items:
        thread = item["thread"]
        asked = [m for m in thread["messages"] if m["author"] == "user" and not m.get("note")]
        block = _item_text(item) + f"\nthread id: {thread['id']}\nanswer to: {asked[-1]['id']}"
        change = item.get("change")
        if change and f"at:{change['id']}" in files:
            block += f"\ntext this change must match, if you revise it: {files['at:' + change['id']]}"
        parts.append(block + "\n")
    return "\n".join(parts)


class AutoAnswer:
    """Watches every review and starts a run when a comment is waiting and nobody is listening."""

    def __init__(self, service, runner: Callable[[list[str], Path, str], RunResult] = run_claude, delay: float = 4.0, poll: float = 2.0, max_attempts: int = 2):
        self.service = service
        self.runner = runner
        self.delay, self.poll, self.max_attempts = delay, poll, max_attempts
        self._first_seen: dict[str, float] = {}
        self._feedback: dict[str, list[str]] = {}
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- life cycle ---------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="redline-auto-answer")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)

    # -- what is remembered about a review, on disk so a restart does not retry what was given up on
    def _meta(self, key: str) -> dict:
        try:
            return json.loads((self.service.store(key).folder / "claude.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_meta(self, key: str, meta: dict) -> None:
        atomic_write(self.service.store(key).folder / "claude.json", json.dumps(meta, indent=2))

    def state(self, key: str) -> dict:
        with self._lock:
            answering = key in self._running
        stuck = self._meta(key).get("stuck", {})
        try:
            owed = {i["thread"]["id"] for i in self.service.pending(key) if i["kind"] == "comment"}
        except Exception:
            owed = set()
        stuck = {tid: why for tid, why in stuck.items() if tid in owed}
        error = None
        if stuck:
            error = f"Claude could not answer {', '.join(sorted(stuck))} by itself ({next(iter(stuck.values()))}). The comment is still there: ask again in other words, or attach a Claude session."
        return {"auto": appconfig.load().auto_answer, "answering": answering, "error": error, "stuck": sorted(stuck)}

    # -- the watch ----------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.wait(self.poll):
            if not appconfig.load().auto_answer:
                continue
            for key in self.service.keys():
                try:
                    self._consider(key)
                except Exception:  # one unreadable review must not stop the others
                    continue

    def _owed(self, key: str) -> list[dict]:
        """Comments waiting for an answer that have not been given up on. Only a comment starts a run."""
        attempts = self._meta(key).get("attempts", {})
        return [i for i in self.service.pending(key) if i["kind"] == "comment" and attempts.get(i["token"], 0) < self.max_attempts]

    def _consider(self, key: str) -> None:
        with self._lock:
            if key in self._running:
                return
        owed = self._owed(key)
        if not owed or self.service.listening(key):
            self._first_seen.pop(key, None)
            return
        since = self._first_seen.setdefault(key, time.monotonic())
        if time.monotonic() - since < self.delay:
            return  # a moment for an attached session to take it, and for a second comment to arrive
        self._first_seen.pop(key, None)
        with self._lock:
            self._running.add(key)
        threading.Thread(target=self._run, args=(key, owed), daemon=True, name=f"redline-answer-{key}").start()

    def _files(self, key: str, owed: list[dict]) -> dict[str, str]:
        """Write the texts a run may need to match, inside the review folder, and return their paths relative to the paper's folder."""
        store = self.service.store(key)
        folder = store.folder / "claude"
        folder.mkdir(exist_ok=True)
        base = store.base_text()
        live = [c for c in store.changes if c.status in LIVE]
        rel = lambda p: os.path.relpath(p, store.project_dir)
        write_text(folder / "proposed.tex", apply_changes(base, live, store.review.scope).text)
        files = {"proposed": rel(folder / "proposed.tex")}
        ids = [c.id for c in store.changes]
        for item in owed:
            change = item.get("change")
            if change and change["id"] in ids:
                before = set(ids[: ids.index(change["id"])])
                name = "".join(ch if ch.isalnum() else "_" for ch in change["id"])
                write_text(folder / f"at-{name}.tex", apply_changes(base, [c for c in live if c.id in before], store.review.scope).text)
                files[f"at:{change['id']}"] = rel(folder / f"at-{name}.tex")
        return files

    def _carry_out(self, key: str, owed: list[dict], out: dict) -> list[str]:
        """Post what the run returned. Returns what could not be done; then no reply is posted and the comments stay owed."""
        from .service import Conflict, NotFound, Refused

        threads = {i["thread"]["id"]: i for i in owed}
        subjects = {i["change"]["id"] for i in owed if i.get("change")}
        problems: list[str] = []
        for rev in out.get("revisions") or []:
            cid = str(rev.get("change", ""))
            if cid not in subjects:
                problems.append(f"the revision of {cid} was not made: none of these comments is on that change")
                continue
            try:
                self.service.revise(key, cid, rev.get("edits") or [], rev.get("why") or None, rev.get("note") or None)
            except (Conflict, Refused, NotFound) as exc:
                problems.append(f"the revision of {cid} was refused: {exc}")
        for prop in out.get("proposals") or []:
            change = {k: prop.get(k) for k in ("id", "kind", "where", "why", "edits")}
            change["kind"] = change.get("kind") or "clarity"
            try:
                self.service.propose(key, change, None, None, prop.get("note") or None)
            except (Conflict, Refused, NotFound) as exc:
                problems.append(f"the proposed change {prop.get('id')} was refused: {exc}")
        if problems:
            return problems
        for rep in out.get("replies") or []:
            tid, text = str(rep.get("thread", "")), str(rep.get("text", "")).strip()
            if tid not in threads or not text:
                continue  # only the threads it was asked about
            asked = [m["id"] for m in threads[tid]["thread"]["messages"] if m["author"] == "user" and not m.get("note")]
            answers = rep.get("answers") if rep.get("answers") in asked else asked[-1]
            try:
                self.service.reply(key, tid, text, answers=answers)
            except (Conflict, Refused, NotFound) as exc:
                problems.append(f"the reply in {tid} was refused: {exc}")
        return problems

    def _run(self, key: str, owed: list[dict]) -> None:
        self.service.emit({"type": "review", "key": key})
        tokens = {i["token"]: i["thread"]["id"] for i in owed}
        failure = None
        try:
            store = self.service.store(key)
            meta = self._meta(key)
            resume = bool(meta.get("session"))
            session = meta.get("session") or str(uuid.uuid4())
            cfg = appconfig.load()
            context = ""
            try:
                context = (store.folder / "context.md").read_text(encoding="utf-8")[:6000]
            except OSError:
                pass
            prompt = prompt_for(key, owed, self._files(key, owed), self._feedback.pop(key, None), context)
            result = self.runner(build_command(cfg, session, resume), store.project_dir, prompt)
            if not result.ok and resume and result.raw is None:
                # The earlier conversation could not be resumed at all (cleared, or from another machine): start a new one.
                session = str(uuid.uuid4())
                result = self.runner(build_command(cfg, session, False), store.project_dir, prompt)
            meta = self._meta(key)
            meta.update({"session": session, "runs": int(meta.get("runs", 0)) + 1, "last": now_iso()})
            self._save_meta(key, meta)
            problems: list[str] = []
            if not result.ok:
                failure = (result.text.strip().splitlines() or ["the run failed"])[-1][:200]
            elif result.structured is None:
                failure = "it returned no answer"
            else:
                problems = self._carry_out(key, owed, result.structured)
                if problems:
                    self._feedback[key] = problems
                    failure = problems[0][:200]
            with open(store.folder / "claude.log", "a", encoding="utf-8") as fh:
                fh.write(f"\n===== {now_iso()} run for {', '.join(tokens)} ({'ok' if failure is None else 'not posted: ' + failure}) =====\n{prompt}\n----- returned -----\n"
                         f"{json.dumps(result.structured, indent=1, ensure_ascii=False) if result.structured else result.text}\n")
        except Exception as exc:
            failure = f"{type(exc).__name__}: {str(exc)[:200]}"
        try:
            still = {i["token"] for i in self.service.pending(key)}
            meta = self._meta(key)
            attempts, stuck = meta.setdefault("attempts", {}), meta.setdefault("stuck", {})
            for token, tid in tokens.items():
                if token in still:
                    attempts[token] = attempts.get(token, 0) + 1
                    if attempts[token] >= self.max_attempts:
                        stuck[tid] = failure or "it did not answer"
                else:
                    stuck.pop(tid, None)
            self._save_meta(key, meta)
        except Exception:
            pass
        with self._lock:
            self._running.discard(key)
        self.service.emit({"type": "review", "key": key})
