"""A Markdown record of a review: every change, its decision and its conversation."""
from __future__ import annotations

from .store import ReviewStore


def markdown(store: ReviewStore) -> str:
    changes = store.changes
    counts = {}
    for c in changes:
        counts[c.status] = counts.get(c.status, 0) + 1
    threads = {t.anchor.get("change"): t for t in store.threads}
    lines = [f"# {store.review.title}", "", f"Source: `{store.main}`", "", ", ".join(f"{n} {status}" for status, n in counts.items()) or "no changes", ""]
    for c in changes:
        status = c.status + (" (in conflict)" if c.conflict else "")
        lines += [f"## {c.id} · {c.kind} · {status}", "", f"**Where:** {c.where}", "", f"**Why:** {c.why}", ""]
        if c.version > 1:
            lines += [f"Version {c.version}.", ""]
        for n, e in enumerate(c.edits, 1):
            lines += [f"Edit {n}, before:", "", "```latex", e.old, "```", "", "after:", "", "```latex", e.new, "```", ""]
        if c.applied:
            lines += [f"Applied {c.applied.get('time')}; backup `{c.applied.get('backup')}`.", ""]
        thread = threads.get(c.id)
        if thread and thread.messages:
            lines += ["**Thread" + (" (resolved)" if thread.state == "resolved" else "") + ":**", ""]
            for m in thread.messages:
                who = "You" if m.author == "user" else "Claude"
                lines += [f"- **{who}** ({m.time}): {m.text}"]
            lines.append("")
    notes = [t for t in store.threads if t.anchor.get("passage")]
    if notes:
        lines += ["## Comments on the text", ""]
    for t in notes:
        p = t.anchor["passage"]
        where = "detached" if p.get("detached") or p.get("base_line") is None else f"line {p['base_line'] + 1}"
        lines += [f"### {t.id} · page {p['page']} · {where}" + (" · resolved" if t.state == "resolved" else ""), "", f"> {p['quote']}", ""]
        for m in t.messages:
            who = "You" if m.author == "user" else "Claude"
            lines += [f"- **{who}** ({m.time}): {m.text}"]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
