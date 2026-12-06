// The side panel: the list of changes, and the selected change in full.
import { el } from "./api.js";
import { plainTex, renderMath, renderMessage } from "./markdown.js";

export { plainTex, renderMath };

const FILTERS = [
  ["all", "All"],
  ["proposed", "Undecided"],
  ["approved", "Approved"],
  ["rejected", "Rejected"],
  ["conflict", "Conflict"],
  ["applied", "Applied"],
];

export function shownStatus(change) {
  return change.conflict ? "conflict" : change.status;
}

// Mark the part of two strings that differs, by common prefix and suffix.
function diffPair(oldText, newText) {
  let a = 0;
  const max = Math.min(oldText.length, newText.length);
  while (a < max && oldText[a] === newText[a]) a++;
  let b = 0;
  while (b < max - a && oldText[oldText.length - 1 - b] === newText[newText.length - 1 - b]) b++;
  const part = (text, cls) => el("pre", { class: cls },
    text.slice(0, a), el("mark", { text: text.slice(a, text.length - b) }), text.slice(text.length - b));
  return [part(oldText, "old"), part(newText, "new")];
}

export class Panel {
  constructor(parent, handlers, reviewKey) {
    this.reviewKey = reviewKey || "";
    this.sending = new Set(); // changes with a comment on its way to the server
    this.openVersions = new Set(); // changes whose previous versions are unfolded
    this.editing = null; // the note being edited: "threadId/messageId"
    this.showResolved = false; // also list conversations that were resolved and put away
    this.expanded = new Set(); // put-away conversations opened up again for a look
    this._drafts = new Map();
    this.claude = { listening: false, waiting: 0 };
    this.labels = {}; // label -> {number, page}, for \\ref links in replies
    this.handlers = handlers; // { onSelect(id), onDecide(id, status), onComment(id, text) -> Promise<bool>, onResolve(tid, resolved) }
    this.threads = new Map(); // change id -> thread
    this.filter = "all";
    this.kind = "all";
    this.open = new Set(); // changes whose source is unfolded
    this.changes = [];
    this.selected = null;
    this.macros = {};
    this.filters = el("div", { class: "filters" });
    this.list = el("div", { class: "items" });
    this.tab = null; // "changes" or "comments"; chosen on the first update
    this.passages = []; // threads anchored to a passage of the text
    this.selectedPassage = null;
    this.tabs = el("div", { class: "tabs" });
    this.el = el("aside", { class: "panel" }, this.tabs, this.filters, this.list);
    // A reference in a reply (Theorem 2.10) is a link into the document.
    this.list.addEventListener("click", (e) => {
      const link = e.target.closest && e.target.closest("a.ref");
      if (!link) return;
      e.preventDefault();
      e.stopPropagation();
      if (this.handlers.onRef) this.handlers.onRef(link.dataset.label);
    });
    // Resting on a reference to an equation shows the equation.
    this.list.addEventListener("mouseover", (e) => {
      const link = e.target.closest && e.target.closest("a.ref");
      if (link && this.handlers.onRefHover) this.handlers.onRefHover(link.dataset.label, link.getBoundingClientRect());
    });
    this.list.addEventListener("mouseout", (e) => {
      const link = e.target.closest && e.target.closest("a.ref");
      if (link && !(e.relatedTarget && link.contains(e.relatedTarget)) && this.handlers.onRefLeave) this.handlers.onRefLeave();
    });
    this.list.addEventListener("scroll", () => this.handlers.onRefLeave && this.handlers.onRefLeave(), { passive: true });
    parent.append(this.el);
  }

  // A comment being typed is kept in the browser until it is sent, so a reload does not lose it.
  _draftKey(id) { return `redline:draft:${this.reviewKey}:${id}`; }
  // Held in memory first, and in the browser's storage when that is allowed, so it also survives a reload.
  draft(id) {
    if (this._drafts.has(id)) return this._drafts.get(id);
    try { return localStorage.getItem(this._draftKey(id)) || ""; } catch (_) { return ""; }
  }
  setDraft(id, text) {
    if (text) this._drafts.set(id, text);
    else this._drafts.delete(id);
    try {
      if (text) localStorage.setItem(this._draftKey(id), text);
      else localStorage.removeItem(this._draftKey(id));
    } catch (_) { /* storage is blocked: the draft lives in memory until the page is closed */ }
  }

  visibleIds() {
    return this.changes.filter((c) => this._matches(c)).map((c) => c.id);
  }

  _matches(change) {
    if (this.kind !== "all" && change.kind !== this.kind) return false;
    if (this.filter === "all") return true;
    return shownStatus(change) === this.filter;
  }

  update(changes, selected, macros, threads, claude) {
    if (claude) this.claude = claude;
    this.changes = changes;
    this.selected = selected;
    this.macros = macros || {};
    if (threads) {
      this.threads = new Map(threads.filter((t) => t.anchor && t.anchor.change).map((t) => [t.anchor.change, t]));
      this.passages = threads.filter((t) => t.anchor && t.anchor.passage);
    }
    if (this.tab === null) this.tab = changes.length ? "changes" : "comments";
    // A comment being typed must survive a redraw: remember the caret, restore it below.
    const active = document.activeElement;
    const typing = active && active.matches && active.matches("[data-testid=comment-box]")
      ? { id: active.dataset.change, start: active.selectionStart, end: active.selectionEnd } : null;
    const editing = active && active.matches && active.matches("[data-testid=note-edit-box]")
      ? { start: active.selectionStart, end: active.selectionEnd } : null;
    const redraw = () => this.update(this.changes, this.selected, this.macros);
    const listed = this.passages.filter((t) => this.passageShown(t));
    const away = this.passages.length - this.passages.filter((t) => !Panel.putAway(t) || Panel.hasNotes(t)).length;
    const owed = listed.filter((t) => t.waiting === "user").length;
    this.tabs.replaceChildren(
      el("button", { class: this.tab === "changes" ? "on" : "", "data-testid": "tab-changes", onclick: () => { this.tab = "changes"; redraw(); } }, `Changes ${changes.length}`),
      el("button", { class: this.tab === "comments" ? "on" : "", "data-testid": "tab-comments", onclick: () => { this.tab = "comments"; redraw(); } },
        `Comments ${listed.length}` + (owed ? ` · ${owed} new` : "")));
    const top = this.list.scrollTop;
    if (this.tab === "comments") {
      this.filters.replaceChildren();
      const toggle = away ? el("a", { class: "muted small show-resolved", "data-testid": "show-resolved", onclick: () => { this.showResolved = !this.showResolved; redraw(); this.handlers.onPassagesChanged && this.handlers.onPassagesChanged(); } },
        this.showResolved ? "Hide resolved conversations" : `Show ${away} resolved conversation${away === 1 ? "" : "s"}`) : null;
      this.list.replaceChildren(...(listed.length ? listed.map((t) => this._passageItem(t))
        : [el("p", { class: "muted empty", "data-testid": "comments-empty", text: "Select any text in the document to comment on it or ask about it." })]), ...(toggle ? [toggle] : []));
    } else {
      const inKind = changes.filter((c) => this.kind === "all" || c.kind === this.kind);
      const count = (name) => inKind.filter((c) => name === "all" || shownStatus(c) === name).length;
      const statusChips = FILTERS.filter(([name]) => name === "all" || name === this.filter || count(name) > 0).map(([name, label]) =>
        el("button", { class: "chip" + (name === this.filter ? " on" : ""), "data-filter": name, onclick: () => { this.filter = name; redraw(); } }, `${label} ${count(name)}`));
      const kinds = [...new Set(changes.map((c) => c.kind))];
      if (!kinds.includes(this.kind)) this.kind = "all";
      const kindChips = kinds.length < 2 ? [] : [["all", "Every kind"], ...kinds.map((k) => [k, k])].map(([name, label]) =>
        el("button", { class: "chip kind" + (name === this.kind ? " on" : ""), "data-filter-kind": name, onclick: () => { this.kind = name; redraw(); } },
          name === "all" ? label : `${label} ${changes.filter((c) => c.kind === name).length}`));
      this.filters.replaceChildren(el("div", { class: "chiprow" }, ...statusChips), kindChips.length ? el("div", { class: "chiprow" }, ...kindChips) : null);
      const shown = changes.filter((c) => this._matches(c));
      this.list.replaceChildren(...(shown.length ? shown.map((c) => this._item(c)) : [el("p", { class: "muted empty", text: changes.length ? "No changes match this filter." : "This review has no proposed changes." })]));
    }
    this.list.scrollTop = top;
    if (typing) {
      const box = this.list.querySelector(`[data-testid=comment-box][data-change="${CSS.escape(typing.id)}"]`);
      if (box) { box.focus(); box.setSelectionRange(typing.start, typing.end); }
    }
    if (editing) {
      const box = this.list.querySelector("[data-testid=note-edit-box]");
      if (box) { box.focus(); box.setSelectionRange(editing.start, editing.end); }
    }
  }

  // Resolved by the user: the conversation is put away. Its notes stay; the rest is hidden
  // (never deleted) until it is asked for.
  static putAway(t) {
    return Boolean(t && t.state === "resolved" && t.resolved_by === "user");
  }

  static hasNotes(t) {
    return Boolean(t && t.messages.some((m) => m.note));
  }

  // Is this passage thread listed and marked in the document?
  passageShown(t) {
    return !Panel.putAway(t) || Panel.hasNotes(t) || this.showResolved || this.expanded.has(t.id);
  }

  static stateOf(t) {
    if (!t) return null;
    if (t.waiting === "claude") return "waiting";
    if (t.waiting === "user") return "replied";
    if (Panel.putAway(t)) return Panel.hasNotes(t) ? "note" : "resolved";
    if (t.state === "resolved") return "resolved";
    return t.messages.length && t.messages.every((m) => m.note) ? "note" : t.state;
  }

  // Show a passage thread in the comments tab.
  showPassage(id) {
    this.tab = "comments";
    this.selectedPassage = id;
    this.update(this.changes, this.selected, this.macros);
    const node = this.list.querySelector(`[data-testid=passage-item][data-thread-id="${CSS.escape(id)}"]`);
    if (node) node.scrollIntoView({ block: "nearest" });
  }

  _passageItem(t) {
    const p = t.anchor.passage;
    const selected = t.id === this.selectedPassage;
    const state = Panel.stateOf(t);
    const head = el("div", { class: "head", onclick: () => this.handlers.onSelectPassage(t.id) },
      el("span", { class: "id", text: t.id }),
      el("span", { class: "quote", text: `“${p.quote}”` }),
      state === "waiting" ? el("span", { class: "tmark waiting", title: "Your comment is waiting for Claude", text: "● asked" }) : null,
      state === "replied" ? el("span", { class: "tmark replied", title: "Claude has replied", text: "● reply" }) : null,
      state === "note" ? el("span", { class: "tmark note", title: "Your own note", text: "note" }) : null,
      el("span", { class: "muted small", text: `p. ${p.page}` }));
    const node = el("div", { class: "pitem" + (selected ? " selected" : ""), "data-testid": "passage-item", "data-thread-id": t.id, "data-thread": state }, head);
    if (selected) {
      const body = el("div", { class: "body" });
      if (p.detached) body.append(el("div", { class: "muted small", "data-testid": "detached-note", text: `Not marked in the document: ${p.detached_reason || "the text it was attached to has changed or gone"}.` }));
      body.append(this._threadBlock(t, `thread:${t.id}`, (text, note) => this.handlers.onReply(t.id, text, note), "Ask a follow-up, or add a note. Cmd+Enter asks Claude; Cmd+Shift+Enter saves a note."));
      node.append(body);
    }
    return node;
  }

  threadState(id) {
    return Panel.stateOf(this.threads.get(id));
  }

  reveal(id) {
    const node = this.list.querySelector(`[data-change="${CSS.escape(id)}"]`);
    if (node) node.scrollIntoView({ block: "nearest" });
  }

  _item(c) {
    const status = shownStatus(c);
    const selected = c.id === this.selected;
    const thread = this.threadState(c.id);
    const where = el("span", { class: "where", text: plainTex(c.where) });
    const head = el("div", { class: "head", onclick: () => this.handlers.onSelect(c.id) },
      el("span", { class: "id", text: c.id }),
      el("span", { class: "kind", text: c.kind }),
      where,
      c.version > 1 ? el("span", { class: "version", "data-testid": "version", text: `v${c.version}` }) : null,
      thread === "waiting" ? el("span", { class: "tmark waiting", title: "Your comment is waiting for Claude", text: "● asked" }) : null,
      thread === "replied" ? el("span", { class: "tmark replied", title: "Claude has replied", text: "● reply" }) : null,
      el("span", { class: "pill", text: status === "proposed" ? "undecided" : status }));
    renderMath(where, this.macros);
    const node = el("div", { class: "item" + (selected ? " selected" : ""), "data-testid": "change-item", "data-change": c.id, "data-status": c.status, "data-conflict": c.conflict ? "1" : null, "data-thread": thread }, head);
    if (selected) node.append(this._body(c));
    return node;
  }

  _body(c) {
    const why = el("div", { class: "why", text: plainTex(c.why) });
    renderMath(why, this.macros);
    const body = el("div", { class: "body" }, why);
    if (c.conflict) {
      body.append(el("div", { class: "conflict" },
        el("strong", { text: "Does not match the text any more. " }),
        "It depended on a change that was rejected, or the source moved on. Claude can rewrite it.",
        el("pre", { text: c.conflict })));
    }
    if (c.status === "applied" && c.applied) {
      body.append(el("div", { class: "muted small", text: `Applied ${c.applied.time}. Backup: ${c.applied.backup}` }));
    }
    const details = el("details", { class: "source", open: this.open.has(c.id) },
      el("summary", { text: `Source before and after (${c.edits.length} edit${c.edits.length === 1 ? "" : "s"})` }),
      ...c.edits.map((e) => el("div", { class: "edit" },
        e.regex || e.count !== 1 ? el("div", { class: "muted small", text: `${e.regex ? "pattern, " : ""}${e.count} place${e.count === 1 ? "" : "s"}` }) : null,
        ...diffPair(e.old, e.new))));
    details.addEventListener("toggle", () => (details.open ? this.open.add(c.id) : this.open.delete(c.id)));
    body.append(details);
    if (c.status === "superseded") {
      // Claude took this change back. It can be restored.
      body.append(el("div", { class: "actions" },
        el("span", { class: "muted small", text: "Withdrawn by Claude." }),
        el("button", { "data-action": "restore", title: "Bring this change back as undecided", onclick: (e) => { e.stopPropagation(); this.handlers.onDecide(c.id, "proposed"); } }, "Restore")));
    }
    if (["proposed", "approved", "rejected"].includes(c.status)) {
      const decide = (status) => (e) => { e.stopPropagation(); this.handlers.onDecide(c.id, status); };
      body.append(el("div", { class: "actions" },
        el("button", { class: "approve" + (c.status === "approved" ? " on" : ""), "data-action": "approve", title: "Approve (a)", onclick: decide("approved") }, "Approve"),
        el("button", { class: "reject" + (c.status === "rejected" ? " on" : ""), "data-action": "reject", title: "Reject (r)", onclick: decide("rejected") }, "Reject"),
        c.status !== "proposed" ? el("button", { class: "undo", "data-action": "undo", title: "Back to undecided (u)", onclick: decide("proposed") }, "Undo") : null));
    }
    if (c.history && c.history.length) {
      const versions = el("details", { class: "source", "data-testid": "previous-versions", open: this.openVersions.has(c.id) },
        el("summary", { text: `Previous version${c.history.length === 1 ? "" : "s"} (${c.history.length})` }),
        ...c.history.slice().reverse().map((h) => el("div", { class: "edit" },
          el("div", { class: "muted small", text: `Version ${h.version}` }),
          ...h.edits.flatMap((e) => diffPair(e.old, e.new)))));
      versions.addEventListener("toggle", () => (versions.open ? this.openVersions.add(c.id) : this.openVersions.delete(c.id)));
      body.insertBefore(versions, body.querySelector(".actions"));
    }
    body.append(this._thread(c));
    return body;
  }

  _thread(c) {
    return this._threadBlock(this.threads.get(c.id), c.id, (text, note) => this.handlers.onComment(c.id, text, note), "Ask about this change, or keep a note. Cmd+Enter asks Claude; Cmd+Shift+Enter saves a note.");
  }

  // One message of a thread. A note (written for oneself) can be edited and deleted.
  _message(t, m) {
    const when = el("span", { class: "muted", text: (m.time || "").replace("T", " ").slice(0, 16) + (m.edited ? " · edited" : "") });
    if (!m.note) {
      // Any message can be dropped, and any can be kept as a note (which makes it editable).
      const tools = el("span", { class: "note-tools" },
        el("a", { "data-testid": "msg-keep", title: "Turn this into your own note, which you can then edit", onclick: () => this.handlers.onKeepAsNote(t.id, m.id) }, "Keep as note"),
        el("a", { "data-testid": "msg-delete", onclick: () => { if (confirm("Delete this message from the conversation?")) this.handlers.onDeleteNote(t.id, m.id); } }, "Delete"));
      return el("div", { class: "msg", "data-author": m.author },
        el("div", { class: "meta" }, el("strong", { text: m.author === "claude" ? "Claude" : "You" }), " ", when, tools),
        renderMessage(m.text, this.macros, this.labels));
    }
    const title = m.origin === "claude" ? "Note · from Claude's answer" : "Note";
    const id = `${t.id}/${m.id}`;
    const redraw = () => this.update(this.changes, this.selected, this.macros);
    if (this.editing === id) {
      const box = el("textarea", { "data-testid": "note-edit-box", rows: 4 });
      box.value = this.draft(`edit:${id}`) || m.text;
      const preview = el("div", { class: "preview" });
      const show = () => preview.replaceChildren(renderMessage(box.value, this.macros, this.labels));
      show();
      box.addEventListener("input", () => { this.setDraft(`edit:${id}`, box.value); show(); });
      const done = () => { this.editing = null; this.setDraft(`edit:${id}`, ""); redraw(); };
      const save = async () => { if (box.value.trim() && await this.handlers.onEditNote(t.id, m.id, box.value.trim())) done(); };
      box.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save(); } });
      return el("div", { class: "msg note", "data-author": "user", "data-note": "1" },
        el("div", { class: "meta" }, el("strong", { text: title }), " ", when), box, preview,
        el("div", { class: "thread-actions" }, el("button", { class: "send", "data-testid": "note-save", onclick: save }, "Save"), el("button", { "data-testid": "note-cancel", onclick: done }, "Cancel")));
    }
    return el("div", { class: "msg note", "data-author": "user", "data-note": "1" },
      el("div", { class: "meta" }, el("strong", { text: title }), " ", when, el("span", { class: "note-tools" },
        el("a", { "data-testid": "note-edit", onclick: () => { this.editing = id; redraw(); } }, "Edit"),
        el("a", { "data-testid": "note-delete", onclick: () => { if (confirm("Delete this note?")) this.handlers.onDeleteNote(t.id, m.id); } }, "Delete"))),
      renderMessage(m.text, this.macros, this.labels));
  }

  // Messages, a box to write in, "Ask Claude" and "Save as note", and Resolve.
  // `draftId` names the draft kept in the browser; `sendText(text, note)` resolves to whether it was saved.
  _threadBlock(t, draftId, sendText, placeholder) {
    const away = Panel.putAway(t) && !this.expanded.has(t.id);
    const hiddenCount = away ? t.messages.filter((m) => !m.note).length : 0;
    const messages = (t ? t.messages : []).filter((m) => !away || m.note).map((m) => this._message(t, m));
    if (hiddenCount) {
      messages.push(el("a", { class: "muted small show-conversation", "data-testid": "show-conversation", onclick: () => { this.expanded.add(t.id); this.update(this.changes, this.selected, this.macros); } },
        `Show the resolved conversation (${hiddenCount} message${hiddenCount === 1 ? "" : "s"})`));
    }
    const box = el("textarea", { "data-testid": "comment-box", "data-change": draftId, rows: 3, placeholder });
    box.value = this.draft(draftId);
    const busy = this.sending.has(draftId);
    const send = el("button", { class: "send", "data-testid": "comment-send", disabled: busy, title: "Send to Claude (Cmd+Enter)" }, "Ask Claude");
    const keep = el("button", { class: "keep", "data-testid": "comment-note", disabled: busy, title: "Save what you typed as a note for yourself; Claude is not asked (Cmd+Shift+Enter)" }, "Save as note");
    const hint = el("div", { class: "muted small saved-hint", "data-testid": "saved-hint", hidden: true,
      text: "This conversation is already saved, exactly as it is, and will be here when you reopen the paper. To keep one of Claude's answers as your own note and trim it, press “Keep as note” on it. To add a note of your own, type it in the box first." });
    // What is being typed, typeset: so a calculation can be checked before it is saved.
    const preview = el("div", { class: "preview", "data-testid": "comment-preview" });
    const show = () => {
      const text = box.value;
      preview.hidden = !/[$\\*`]/.test(text);
      if (!preview.hidden) preview.replaceChildren(renderMessage(text, this.macros, this.labels));
    };
    show();
    const submit = async (note) => {
      const text = box.value.trim();
      if (!text) {
        // Nothing typed. "Save as note" is often pressed to keep the conversation: say that it is kept already.
        box.focus();
        box.classList.add("empty");
        setTimeout(() => box.classList.remove("empty"), 900);
        if (note && t && t.messages.length) hint.hidden = false;
        return;
      }
      if (this.sending.has(draftId)) return; // a second Cmd+Enter while the first is on its way
      this.sending.add(draftId);
      send.disabled = keep.disabled = true;
      let sent = false;
      try {
        sent = await sendText(text, note);
      } finally {
        this.sending.delete(draftId);
      }
      if (sent) this.setDraft(draftId, "");
      const live = this.list.querySelector(`[data-testid=comment-box][data-change="${CSS.escape(draftId)}"]`);
      if (live && sent) { live.value = ""; live.dispatchEvent(new Event("input")); }
      for (const b of this.list.querySelectorAll("[data-testid=comment-send], [data-testid=comment-note]")) b.disabled = false;
    };
    box.addEventListener("input", () => { this.setDraft(draftId, box.value); show(); });
    box.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit(e.shiftKey); } });
    send.addEventListener("click", () => submit(false));
    keep.addEventListener("click", () => submit(true));
    const resolve = t ? el("button", { class: "resolve", "data-testid": "thread-resolve",
      title: t.state === "resolved" ? "Bring this conversation back" : "Put this conversation away. Your notes stay; the rest is hidden, not deleted.",
      onclick: () => { this.expanded.delete(t.id); this.handlers.onResolve(t.id, t.state !== "resolved"); } }, t.state === "resolved" ? "Reopen" : "Resolve") : null;
    let noteText = null;
    if (t && t.waiting === "claude" && (this.claude.stuck || []).includes(t.id)) {
      noteText = "Claude could not answer this by itself. Ask again in other words, or attach a Claude session to this review.";
    } else if (t && t.waiting === "claude") {
      noteText = this.claude.listening ? "Saved. Claude is listening and will answer here."
        : this.claude.answering ? "Saved. Claude is answering…"
          : this.claude.auto ? "Saved. Claude will answer here in about half a minute."
            : "Saved, but no Claude session is attached. It will be answered when one attaches.";
    } else if (t && t.state === "resolved") {
      noteText = Panel.putAway(t) ? "Resolved: the conversation is put away, your notes stay" : "Resolved";
    }
    const note = noteText ? el("span", { class: "muted small", "data-testid": "thread-note", text: noteText }) : null;
    return el("div", { class: "thread" }, ...messages, box, preview, el("div", { class: "thread-actions" }, send, keep, resolve, note), hint);
  }
}
