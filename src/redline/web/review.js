// The review screen: top bar, banners, the three views of the document, and the panel.
import { api, el, onEvent } from "./api.js";
import { openApplyDialog } from "./applydialog.js";
import { Panel, shownStatus } from "./panel.js";
import { PdfView } from "./pdfview.js";
import { EquationPreview } from "./eqpreview.js";

const VIEWS = [["original", "Original"], ["changes", "Changes"], ["proposed", "Proposed"]];

export function renderReview(root, key) {
  const state = { detail: null, selected: null, selectedPassage: null, view: "changes", macros: {}, zoom: 1, busy: false, again: false, gone: false, offline: false, notice: null, retry: null, lastTyped: 0 };
  const views = {};

  const title = el("span", { class: "title" });
  const viewButtons = VIEWS.map(([name, label], i) => el("button", { class: "viewbtn", "data-view": name, title: `${label} (${i + 1})`, onclick: () => setView(name) }, label));
  const progress = el("span", { class: "progress", "data-testid": "progress" });
  const buildStatus = el("span", { class: "build-status", "data-testid": "build-status" });
  const claude = el("span", { class: "claude", "data-testid": "claude", title: `To attach a session, say in Claude Code: attach to the Redline review ${key}` });
  const applyButton = el("button", { class: "primary", "data-testid": "apply", onclick: () => openApplyDialog(key, state.detail, () => refresh()) }, "Apply approved");
  const rebuildButton = el("button", { class: "zoom", "data-testid": "rebuild", title: "Rebuild the document from scratch", onclick: () => api.rebuild(key).catch(() => refresh()) }, "↻");
  const zoomOut = el("button", { class: "zoom", title: "Smaller", onclick: () => setZoom(state.zoom / 1.15) }, "−");
  const zoomIn = el("button", { class: "zoom", title: "Larger", onclick: () => setZoom(state.zoom * 1.15) }, "+");
  const topbar = el("header", { class: "topbar" },
    el("a", { class: "homelink", href: "#/", title: "All reviews" }, "Redline"), title,
    el("div", { class: "segmented" }, ...viewButtons), el("div", { class: "zooms" }, zoomOut, zoomIn, rebuildButton),
    el("span", { class: "spacer" }), buildStatus, claude, progress, applyButton);
  const alerts = el("div", { class: "banners" }); // connection and unsaved-decision notices; never cleared by a redraw of the review
  const banners = el("div", { class: "banners" });
  const stack = el("div", { class: "pdfstack" });
  const main = el("div", { class: "main" }, stack);
  // The panel's width is the user's: dragged on the strip beside it, kept between visits.
  const PANEL_DEFAULT = 420, PANEL_MIN = 300, DOC_MIN = 360, PANEL_KEY = "redline:panel-width";
  const gutter = el("div", { class: "gutter", "data-testid": "panel-gutter", title: "Drag to resize the panel. Double-click to reset." });
  const setPanelWidth = (w) => {
    const max = Math.max(PANEL_MIN, (main.clientWidth || window.innerWidth) - DOC_MIN - 6);
    const width = Math.round(Math.min(max, Math.max(PANEL_MIN, w)));
    main.style.setProperty("--panel-width", `${width}px`);
    return width;
  };
  setPanelWidth(Number(localStorage.getItem(PANEL_KEY)) || PANEL_DEFAULT);
  // While dragging, a transparent shield covers the window and carries the resize cursor, so
  // nothing on the page has its cursor changed. Every way a drag can end removes the shield,
  // including a release that was never delivered (the next move arrives with no button down).
  let dragging = null;
  const endDrag = (x) => {
    if (!dragging) return;
    const { shield, right, moved } = dragging;
    dragging = null;
    window.removeEventListener("pointermove", onDragMove, true);
    window.removeEventListener("pointerup", onDragUp, true);
    window.removeEventListener("pointercancel", onDragCancel, true);
    window.removeEventListener("blur", onDragCancel);
    if (shield) shield.remove();
    gutter.classList.remove("dragging");
    if (!moved) return; // a click or a double-click, not a drag: nothing changes
    if (typeof x === "number") setPanelWidth(right - x);
    localStorage.setItem(PANEL_KEY, String(parseInt(main.style.getPropertyValue("--panel-width"), 10) || PANEL_DEFAULT));
    onResize();
  };
  function onDragMove(ev) {
    if (!dragging) return;
    if (ev.buttons === 0) { endDrag(); return; }
    // The shield only goes up once the pointer has really moved, so a double-click still
    // lands on the strip and resets it.
    if (!dragging.moved) {
      if (Math.abs(ev.clientX - dragging.startX) < 3) return;
      dragging.moved = true;
      dragging.shield = el("div", { class: "drag-shield", "data-testid": "drag-shield" });
      document.body.append(dragging.shield);
      gutter.classList.add("dragging");
    }
    setPanelWidth(dragging.right - ev.clientX);
  }
  function onDragUp(ev) { endDrag(ev.clientX); }
  function onDragCancel() { endDrag(); }
  gutter.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    endDrag();
    dragging = { shield: null, moved: false, startX: e.clientX, right: main.getBoundingClientRect().right };
    window.addEventListener("pointermove", onDragMove, true);
    window.addEventListener("pointerup", onDragUp, true);
    window.addEventListener("pointercancel", onDragCancel, true);
    window.addEventListener("blur", onDragCancel);
  });
  gutter.addEventListener("dblclick", () => {
    localStorage.removeItem(PANEL_KEY);
    setPanelWidth(PANEL_DEFAULT);
    onResize();
  });

  const preview = new EquationPreview();
  preview.context = () => {
    const pv = views[state.view];
    return pv && pv.doc ? { key, view: state.view, build: pv.url, doc: pv.doc } : null;
  };
  const panel = new Panel(main, {
    onRefHover: (label, rect) => preview.hover(label, rect),
    onRefLeave: () => preview.leave(),
    onSelect: (id) => select(id, { pdf: true }),
    onDecide: decide,
    onComment: (id, text, note) => send(() => api.comment(key, id, text, note), note ? `Your note on ${id}` : `Your comment on ${id}`),
    onResolve: (tid, resolved) => api.resolveThread(key, tid, resolved).then(refresh, refresh),
    onReply: (tid, text, note) => send(() => api.say(key, tid, text, note), note ? `Your note in ${tid}` : `Your reply in ${tid}`),
    onEditNote: (tid, mid, text) => send(() => api.editNote(key, tid, mid, text), "Your edit"),
    onDeleteNote: (tid, mid) => send(() => api.deleteNote(key, tid, mid), "The deletion"),
    onKeepAsNote: (tid, mid) => send(() => api.keepAsNote(key, tid, mid), "Keeping it as a note"),
    onSelectPassage: (id) => selectPassage(id, { pdf: true }),
    onPassagesChanged: () => { const pv = views[state.view]; if (pv && state.detail) setRegions(pv); },
    onRef: async (label) => {
      try {
        const where = await api.label(key, state.view, label);
        const pv = views[state.view];
        if (pv) pv.scrollToBox(where.page, where.box);
      } catch (_) { /* the label is not in this view */ }
    },
  }, key);
  main.insertBefore(gutter, panel.el);

  // Send something the user typed. If it does not arrive, say so and keep the text where it was.
  async function send(request, what) {
    try {
      await request();
      state.notice = null;
      drawAlerts();
      refresh();
      return true;
    } catch (err) {
      state.notice = `${what} was not saved (${err.message}). It is still in the box.`;
      drawAlerts();
      return false;
    }
  }
  const screen = el("div", { class: "review" }, topbar, el("div", {}, alerts, banners), main);
  root.append(screen);

  function pdfView(name) {
    if (!views[name]) {
      views[name] = new PdfView(stack, name);
      views[name].zoom = state.zoom;
      views[name].onRegionClick = (id) => select(id, { panel: true });
      views[name].onPassageClick = (id) => selectPassage(id, {});
      views[name].macros = state.macros;
      views[name].onLinkHover = (label, rect) => preview.hover(label, rect);
      views[name].onLinkLeave = () => preview.leave();
      views[name].onComment = (passage, text, note) => send(() => api.commentPassage(key, passage, text, note).then((t) => { state.selectedPassage = t.id; panel.tab = "comments"; panel.selectedPassage = t.id; }), "Your comment");
      views[name].draft = { get: () => panel.draft("passage"), set: (text) => panel.setDraft("passage", text) };
    }
    return views[name];
  }

  function threadById() {
    return Object.fromEntries(state.detail.changes.map((c) => [c.id, panel.threadState(c.id)]).filter(([, v]) => v));
  }

  function setRegions(pv) {
    pv.setRegions(state.detail.regions[state.view] || {}, statusById(), state.detail.changes.map((c) => c.id), threadById());
    pv.setPassages(passageMarks(), state.selectedPassage);
  }

  // Where each commented passage is drawn in the view on screen: the exact selection while the
  // document is still the build it was made in, otherwise its paragraph.
  function passageMarks() {
    const d = state.detail;
    const byParagraph = ((d.regions.passages || {})[state.view]) || {};
    const marks = [];
    for (const t of d.threads || []) {
      const p = t.anchor && t.anchor.passage;
      if (!p || p.detached || !panel.passageShown(t)) continue; // a conversation put away is not marked
      const pv = views[state.view];
      const exact = p.view === state.view && pv && pv.buildId && p.build === pv.buildId;
      const boxes = exact ? p.rects.map((r) => ({ page: r.page || p.page, x: r.x, y: r.y, w: r.w, h: r.h })) : (byParagraph[t.id] || []);
      if (boxes.length) marks.push({ id: t.id, boxes, state: Panel.stateOf(t) });
    }
    return marks;
  }

  function selectPassage(id, opts) {
    state.selectedPassage = id;
    panel.showPassage(id);
    const pv = views[state.view];
    if (pv) {
      pv.setSelectedPassage(id);
      if (opts.pdf) pv.scrollToPassage(id);
    }
    const thread = (state.detail.threads || []).find((t) => t.id === id);
    if (thread && thread.waiting === "user") api.seen(key, id).then(refresh, () => {});
  }

  function statusById() {
    return Object.fromEntries(state.detail.changes.map((c) => [c.id, shownStatus(c)]));
  }

  // Refreshes run one at a time; a request during one runs once more afterwards.
  async function refresh() {
    if (state.busy) { state.again = true; return; }
    state.busy = true;
    try {
      do {
        state.again = false;
        let detail;
        try {
          detail = await api.getReview(key);
        } catch (err) {
          state.offline = true;
          drawAlerts();
          clearTimeout(state.retry);
          state.retry = setTimeout(refresh, 3000);
          return;
        }
        state.offline = false;
        drawAlerts();
        if (state.gone) return;
        state.detail = detail;
        if (state.selected && !detail.changes.some((c) => c.id === state.selected)) state.selected = null;
        draw();
        await syncView();
      } while (state.again && !state.gone);
    } finally {
      state.busy = false;
    }
  }

  function drawAlerts() {
    const notes = [];
    if (state.offline) {
      notes.push(el("div", { class: "banner error", "data-testid": "offline" },
        el("strong", { text: "The Redline server is not answering. " }), "Decisions are not being saved. Trying again every few seconds. If it stays like this, run ", el("code", { text: "redline open" }), " in a terminal."));
    }
    if (state.notice) {
      notes.push(el("div", { class: "banner error", "data-testid": "unsaved" }, state.notice, " ",
        el("button", { onclick: () => { state.notice = null; drawAlerts(); } }, "Dismiss")));
    }
    alerts.replaceChildren(...notes);
  }

  function draw() {
    const d = state.detail;
    document.title = `${d.review.title} · Redline`;
    title.textContent = d.review.title;
    const counted = d.changes.filter((c) => c.status !== "superseded");
    const decided = counted.filter((c) => c.status !== "proposed").length;
    progress.textContent = `${decided} of ${counted.length} decided`;
    const approved = d.changes.filter((c) => c.status === "approved").length;
    applyButton.textContent = `Apply approved (${approved})`;
    applyButton.disabled = approved === 0;
    const running = d.build.status === "running" || d.build.status === "idle";
    buildStatus.textContent = running ? "Updating the document…" : "";
    buildStatus.classList.toggle("on", running);
    for (const b of viewButtons) b.classList.toggle("on", b.dataset.view === state.view);
    // A review with no changes is for reading: one view, nothing to apply.
    const reading = d.changes.length === 0;
    applyButton.hidden = reading;
    progress.hidden = reading;
    topbar.querySelector(".segmented").hidden = reading;

    const notes = [];
    if (d.drift) {
      notes.push(el("div", { class: "banner warn", "data-testid": "drift" },
        "The source file has changed outside Redline since this review was built. ",
        el("button", { onclick: async (e) => { e.target.disabled = true; await api.rebase(key); refresh(); } }, "Rebase onto the current file")));
    }
    if (d.build.status === "failed") {
      notes.push(el("div", { class: "banner error", "data-testid": "build-error" },
        el("strong", { text: "The document did not build. " }), "The last change to the proposed text is the likely cause. The Original view still works.",
        el("pre", { text: d.build.error || "" })));
    } else if (d.build.views.changes && d.build.views.changes.fallback) {
      notes.push(el("div", { class: "banner warn", "data-testid": "fallback" },
        "The marked-up version did not compile, so Changes shows the proposed text with the changed regions marked.",
        el("details", {}, el("summary", { text: "Error" }), el("pre", { text: d.build.views.changes.error || "" }))));
    }
    const c = d.claude || { listening: false, waiting: 0 };
    // Who answers a comment: a Claude session that is attached, or Redline starting Claude itself.
    const who = c.listening ? "listening" : c.answering ? "answering…" : c.auto ? "on call" : "not attached";
    claude.textContent = `Claude: ${who}` + (c.waiting ? ` · ${c.waiting} waiting` : "");
    claude.title = c.listening ? "A Claude session is attached to this review."
      : c.auto ? "No session is attached. Redline starts Claude by itself to answer a comment; it takes about half a minute. That run can only read this paper's folder: Redline posts its answer, and it cannot change or apply anything."
        : `No session is attached. In Claude Code say: attach to the Redline review ${key}. Or switch automatic answers on, on the home screen.`;
    claude.classList.toggle("on", Boolean(c.listening || c.auto));
    claude.classList.toggle("owed", !c.listening && !c.auto && c.waiting > 0);
    if (c.error) notes.push(el("div", { class: "banner warn", "data-testid": "claude-error" }, c.error));
    banners.replaceChildren(...notes);
    panel.update(d.changes, state.selected, state.macros, d.threads || [], c);
  }

  async function syncView() {
    const d = state.detail;
    const name = state.view;
    const pv = pdfView(name);
    for (const [other, view] of Object.entries(views)) view.el.classList.toggle("active", other === name);
    const v = d.build.views[name];
    const running = d.build.status === "running" || d.build.status === "idle";
    if (!v || !v.pdf) {
      if (running) pv.setMessage("Building the document. A long paper takes about a minute.");
      else pv.setMessage("This view could not be built.", (v && v.error) || d.build.error || "");
      return;
    }
    // While a build runs, keep showing what is there; reload once it has finished.
    if (!running || !pv.url) {
      await pv.load(api.pdfUrl(key, name, running ? "previous" : `${d.build.build_id}-${v.pdf}`));
      pv.buildId = running ? "" : d.build.build_id; // which build the page on screen is
    }
    if (state.gone || state.view !== name) return;
    setRegions(pv);
    pv.setSelected(state.selected);
    // Labels of the document on screen, so \\ref in replies can show its number and link there.
    const stamp = `${name}:${d.build.build_id}`;
    if (!running && state.labelsFor !== stamp) {
      state.labelsFor = stamp;
      api.labels(key, name).then((labels) => { panel.labels = labels; panel.update(state.detail.changes, state.selected, state.macros); }, () => {});
      api.anchors(key, name).then((anchors) => { pv.anchors = anchors; }, () => {});
    }
  }

  function select(id, opts = {}) {
    state.selected = id;
    if (opts.panel) panel.tab = "changes"; // a change clicked in the document is shown in the panel, whatever tab was open
    panel.update(state.detail.changes, id, state.macros);
    // Opening a change whose thread has a reply from Claude counts as reading it.
    const thread = (state.detail.threads || []).find((t) => t.anchor && t.anchor.change === id);
    if (thread && thread.waiting === "user") api.seen(key, thread.id).then(refresh, () => {});
    const pv = views[state.view];
    if (pv) {
      pv.setSelected(id);
      if (opts.pdf) pv.scrollToChange(id);
    }
    if (opts.panel) panel.reveal(id);
  }

  async function decide(id, status) {
    const change = state.detail.changes.find((c) => c.id === id);
    if (!change || !["proposed", "approved", "rejected", "superseded"].includes(change.status)) return;
    const before = change.status;
    const show = () => {
      draw();
      const pv = views[state.view];
      if (pv) setRegions(pv);
    };
    change.status = status; // show it at once; the server's answer follows
    show();
    try {
      await api.decide(key, id, status, change.version);
      state.notice = null;
    } catch (err) {
      // It was not saved, so it must not look saved.
      const now = state.detail.changes.find((c) => c.id === id);
      if (now && now.status === status) now.status = before;
      state.notice = `Your decision on ${id} was not saved (${err.message}). It is back to what it was.`;
      show();
    }
    drawAlerts();
    refresh();
  }

  async function setView(name) {
    if (name === state.view || !state.detail) return;
    const old = views[state.view];
    const anchor = old && old.doc ? { near: old.changeNearCentre(), position: old.position() } : null;
    state.view = name;
    for (const b of viewButtons) b.classList.toggle("on", b.dataset.view === name);
    await syncView();
    const pv = views[name];
    if (!pv.doc || state.view !== name) return;
    if (state.selected && pv.hasChange(state.selected)) {
      const same = anchor && anchor.near && anchor.near.id === state.selected ? anchor.near.offset : null;
      pv.scrollToChange(state.selected, same);
    } else if (anchor && anchor.near && pv.scrollToChange(anchor.near.id, anchor.near.offset)) {
      // kept the nearest change in place
    } else if (anchor) {
      pv.scrollToPosition(anchor.position);
    }
  }

  function setZoom(zoom) {
    state.zoom = Math.min(2.5, Math.max(0.5, zoom));
    for (const view of Object.values(views)) {
      if (view.el.classList.contains("active")) view.setZoom(state.zoom);
      else { view.zoom = state.zoom; view.url = null; view.doc = null; }
    }
  }

  function step(delta, onlyUndecided) {
    let ids = panel.visibleIds();
    if (onlyUndecided) {
      const open = new Set(state.detail.changes.filter((c) => c.status === "proposed" && !c.conflict).map((c) => c.id));
      ids = ids.filter((id) => open.has(id) || id === state.selected);
    }
    if (!ids.length) return;
    const at = ids.indexOf(state.selected);
    const next = at < 0 ? (delta > 0 ? 0 : ids.length - 1) : Math.min(ids.length - 1, Math.max(0, at + delta));
    select(ids[next], { pdf: true, panel: true });
  }

  // Keyboard shortcuts. They act only on what the panel is showing, and never while a comment
  // is being written: a keystroke meant for a comment must not approve or reject anything.
  function onKey(e) {
    if (!state.detail || e.metaKey || e.ctrlKey || e.altKey) return;
    if (document.querySelector("dialog[open]") || document.querySelector("[data-testid=passage-composer]")) return;
    // Someone who was typing in a box a moment ago is still typing, even if a redraw took the box away.
    if (Date.now() - state.lastTyped < 1500) return;
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || e.target.isContentEditable) return;
    const k = e.key;
    const reading = state.detail.changes.length === 0;
    const onChanges = panel.tab === "changes";
    const shown = onChanges && state.selected && panel.visibleIds().includes(state.selected);
    if (k === "Escape") { const pv = views[state.view]; if (!pv || !pv.dismissSelection()) return; }
    else if (k === "j" && onChanges) step(1);
    else if (k === "k" && onChanges) step(-1);
    else if (k === "n" && onChanges) step(1, true);
    else if (k === "a" && shown) decide(state.selected, "approved");
    else if (k === "r" && shown) decide(state.selected, "rejected");
    else if (k === "u" && shown) decide(state.selected, "proposed");
    else if (k === "1" && !reading) setView("original");
    else if (k === "2" && !reading) setView("changes");
    else if (k === "3" && !reading) setView("proposed");
    else return;
    e.preventDefault();
  }

  let resizeTimer = null;
  function onResize() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { const pv = views[state.view]; if (pv) pv.relayout(); }, 150);
  }

  const noteTyping = (e) => {
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "textarea" || tag === "input" || e.target.isContentEditable) state.lastTyped = Date.now();
  };
  document.addEventListener("keydown", noteTyping, true);
  document.addEventListener("keydown", onKey);
  window.addEventListener("resize", onResize);
  // On every (re)connection of the event stream, catch up: the server may have restarted.
  const stopEvents = onEvent((event) => { if (event.key === key) refresh(); }, () => refresh());
  api.macros(key).then((m) => { state.macros = m; for (const view of Object.values(views)) view.macros = m; if (state.detail) panel.update(state.detail.changes, state.selected, m); }).catch(() => {});
  refresh();
  // Whether Claude is listening can change without any event (a session ends), so look now and then.
  const ticker = setInterval(refresh, 20000);

  return () => {
    state.gone = true;
    clearTimeout(state.retry);
    clearInterval(ticker);
    stopEvents();
    document.removeEventListener("keydown", onKey);
    document.removeEventListener("keydown", noteTyping, true);
    window.removeEventListener("resize", onResize);
    preview.leave();
    preview.tip.remove();
    endDrag();
  };
}
