"""What a review still needs from Claude, and how to say it to a session.

Derived from the review's state, not from a log position, so nothing is missed
when no session was listening: a comment stays owed until it is answered.
"""
from __future__ import annotations

import hashlib
import json

from .build import BuildState
from .model import LIVE
from .store import ReviewStore

END = "=== end ==="


def _clip(text: str, limit: int = 700) -> str:
    text = text.rstrip("\n")
    return text if len(text) <= limit else text[:limit] + f" … [{len(text) - limit} more characters]"


def _change_lines(change: dict) -> list[str]:
    lines = [
        f"change {change['id']} [{change['kind']}] {change['where']}  (status: {change['status']}, version {change.get('version', 1)})",
        f"why: {change['why']}",
        "edits:",
    ]
    for n, e in enumerate(change["edits"], 1):
        n_places = f"{e.get('count', 1)} place{'' if e.get('count', 1) == 1 else 's'}"
        note = f"  (pattern, {n_places})" if e.get("regex") else (f"  ({n_places})" if e.get("count", 1) != 1 else "")
        lines.append(f"  {n}. old: {_clip(e['old'])}{note}")
        lines.append(f"     new: {_clip(e['new'])}")
    return lines


def _header(title: str, key: str, store: ReviewStore) -> list[str]:
    return [f"=== redline: {title} ===", f"review: {key}", f"file: {store.main}"]


NOTES = "Messages marked 'note' are notes the user wrote for himself. They are context, not questions: do not answer them unless his comment refers to them."
RULES = "Do not edit the file above directly, and do not run redline apply because of a comment: changes reach the file only when the user applies them."


def _comment_text(key: str, store: ReviewStore, change: dict, thread: dict) -> str:
    tid = thread["id"]
    last = [m for m in thread["messages"] if m["author"] == "user" and not m.get("note")][-1]["id"]
    lines = _header(f"comment on change {change['id']}", key, store) + _change_lines(change)
    lines.append(f"thread {tid}:")
    for m in thread["messages"]:
        lines.append(f"  [{m['id']} {m['author']}{' note' if m.get('note') else ''}{' (kept from an answer of yours)' if m.get('origin') == 'claude' else ''} {m['time']}] {m['text']}")
    lines += [
        "This is the user's comment, typed in the Redline app. Answer it once, in the thread.",
        NOTES,
        "Write the reply (Markdown, LaTeX) to a file, or pass it on standard input with a quoted heredoc so that $ and backticks arrive intact:",
        f"  redline reply {key} {tid} --answers {last} --file reply.md        (add --resolve to close the thread)",
        f"  redline reply {key} {tid} --answers {last} --file - <<'EOF'",
        "  ...reply...",
        "  EOF",
    ]
    if change["status"] in ("applied", "superseded"):
        lines += [
            f"The change is already {change['status']}. If the text should change further, add a new change:",
            f"  redline text {key}        (the text a new change must match)",
            f"  redline propose {key} --file change.json        (a \"note\" key in the file goes to the new change's thread)",
        ]
    else:
        lines += [
            "If the change itself should be different, revise it and say what changed:",
            f"  redline text {key} --at {change['id']}        (the text its edits must match)",
            f"  redline revise {key} {change['id']} --answers {last} --file edits.json        (the file: {{\"edits\": [...], \"why\": \"...\", \"note\": \"what changed, for the thread\"}})",
        ]
    lines += [f"Full text of every change: redline export {key}", RULES, END]
    return "\n".join(lines)


def _passage_text(key: str, store: ReviewStore, thread: dict, base_lines: list[str], drift: bool) -> str:
    tid, p = thread["id"], thread["anchor"]["passage"]
    last = [m for m in thread["messages"] if m["author"] == "user" and not m.get("note")][-1]["id"]
    lines = _header(f"comment on a passage (thread {tid})", key, store)
    lines.append(f"passage, page {p['page']} of the {p['view'].capitalize()} view: \"{_clip(p['quote'], 500)}\"")
    if p.get("detached") or p.get("base_line") is None:
        lines.append(f"source: not placed ({p.get('detached_reason') or 'the text it was attached to is no longer in the source'}). Go by the quote.")
    else:
        where = f"{store.main.name} line {p['base_line'] + 1}"
        lines.append(f"source: {where}" + (" in the review's snapshot. The file on disk has changed since, so this line number may be off there: find the text itself" if drift else ""))
        if p["base_line"] < len(base_lines):
            lines.append(f"  {_clip(base_lines[p['base_line']], 900)}")
    lines.append(f"thread {tid}:")
    for m in thread["messages"]:
        lines.append(f"  [{m['id']} {m['author']}{' note' if m.get('note') else ''}{' (kept from an answer of yours)' if m.get('origin') == 'claude' else ''} {m['time']}] {m['text']}")
    lines += [
        "This is the user's comment on text he selected in the Redline app. It may be a question about the paper or a request. Answer it once, in the thread.",
        NOTES,
        "Write the reply (Markdown, LaTeX; \\ref{label} becomes a link into the PDF) to a file, or use a quoted heredoc so that $ and backticks arrive intact:",
        f"  redline reply {key} {tid} --answers {last} --file reply.md        (add --resolve to close the thread)",
        f"  redline reply {key} {tid} --answers {last} --file - <<'EOF'",
        "  ...reply...",
        "  EOF",
        "If an edit to the text is called for, propose it as a change for him to decide, and say so in the reply:",
        f"  redline text {key}        (the text a new change must match)",
        f"  redline propose {key} --file change.json",
        RULES,
        END,
    ]
    return "\n".join(lines)


def _conflict_text(key: str, store: ReviewStore, change: dict) -> str:
    lines = _header(f"change {change['id']} no longer matches", key, store) + _change_lines(change)
    lines += [
        f"reason: {change['conflict']}",
        "It depended on a change that was rejected, or the source moved on. Rewrite its edits against the current text:",
        f"  redline text {key} --at {change['id']}",
        f"  redline revise {key} {change['id']} --file edits.json",
        "or, if it is no longer wanted, take it back:",
        f"  redline withdraw {key} {change['id']}",
        RULES,
        END,
    ]
    return "\n".join(lines)


def items(store: ReviewStore, state: BuildState, key: str, since: str | None = None) -> list[dict]:
    """Everything owed to the user right now, each with a stable ``token`` and a ``text`` block."""
    out: list[dict] = []
    changes = {c.id: c for c in store.changes}
    base_lines: list[str] | None = None
    for thread in store.threads:
        if thread.waiting != "claude" or not thread.messages:
            continue
        if thread.anchor.get("passage") is not None:
            asked = [m for m in thread.messages if m.author == "user" and not m.note]
            if not asked:
                continue
            if base_lines is None:
                base = store.base_text()
                base_lines = base.split("\n")
                try:  # looked up now, not at the last build: the file may have been edited since
                    drift = store.source_text() != base
                except OSError:
                    drift = True
            td = thread.to_dict()
            out.append({"token": f"comment:{thread.id}:{asked[-1].id}:{asked[-1].time}", "kind": "comment", "thread": td, "text": _passage_text(key, store, td, base_lines, drift)})
            continue
        change = changes.get(thread.anchor.get("change"))
        if change is None:
            continue
        cd, td = change.to_dict(), thread.to_dict()
        asked = [m for m in thread.messages if m.author == "user" and not m.note]
        if not asked:
            continue
        out.append({"token": f"comment:{thread.id}:{asked[-1].id}:{asked[-1].time}", "kind": "comment", "change": cd, "thread": td, "text": _comment_text(key, store, cd, td)})
    for change in store.changes:
        if change.conflict and change.status in LIVE:
            digest = hashlib.sha256(change.conflict.encode()).hexdigest()[:8]
            cd = change.to_dict()
            out.append({"token": f"conflict:{change.id}:{digest}", "kind": "conflict", "change": cd, "text": _conflict_text(key, store, cd)})
    if state.status == "failed":
        if (state.error or "").startswith("The original does not compile"):
            advice = "The paper itself does not compile, before any proposed change. This is not something a change can fix: tell the user."
        else:
            advice = "The last change to the proposed text is the likely cause. Find it and fix it with redline revise (or redline withdraw); the build then runs again."
        text = "\n".join(_header("the document does not build", key, store) + [state.error or "", advice, RULES, END])
        out.append({"token": f"build:{state.build_id}", "kind": "build-failed", "text": text})
    else:
        marked = state.views.get("changes")
        if marked is not None and marked.fallback:
            text = "\n".join(_header("the marked-up (Changes) view did not compile", key, store) + [
                marked.error or "",
                "The proposed text itself compiles, and the user sees it with the changed regions marked instead of the latexdiff markup.",
                "Usually one change breaks latexdiff's markup (an edit that cuts through an environment or a macro argument). If you can tell which, revise it so the edit covers whole units.",
                RULES, END])
            out.append({"token": f"changes-view:{state.build_id}", "kind": "changes-view", "text": text})
    if since:
        for line in (store.folder / "events.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "applied" and event.get("time", "") > since:
                text = "\n".join(_header("changes were applied to the source", key, store) + [
                    f"applied: {', '.join(event.get('changes', []))}", f"backup: {event.get('backup')}",
                    "The source file on disk has changed. Re-read it before quoting it.", END])
                out.append({"token": f"applied:{event['time']}", "kind": "applied", "text": text})
    return out
