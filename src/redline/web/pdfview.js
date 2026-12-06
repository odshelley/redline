// One view of the document: the PDF pages with selectable text, a clickable region for
// every change, and a mark for every passage a comment is anchored to.
import * as pdfjs from "/vendor/pdfjs/pdf.min.mjs";
import { el } from "./api.js";
import { renderMessage } from "./markdown.js";

pdfjs.GlobalWorkerOptions.workerSrc = "/vendor/pdfjs/pdf.worker.min.mjs";

const PAGE_GAP = 16;

export class PdfView {
  constructor(parent, view) {
    this.view = view;
    this.el = el("div", { class: "pdfview", "data-view": view });
    // The pages live in their own container. It is rebuilt on every layout; the comment
    // composer sits beside it and is never detached, so it keeps the cursor while one types.
    this.pagesEl = el("div", { class: "pages" });
    this.el.append(this.pagesEl);
    parent.append(this.el);
    this.url = null;
    this.buildId = "";      // the build of the PDF on screen
    this.doc = null;
    this.pages = [];
    this.regions = {};      // change id -> [{page, x, y, w, h}] in PDF points
    this.statusById = {};   // change id -> status
    this.threadById = {};   // change id -> thread marker
    this.order = [];        // change ids in list order
    this.passages = [];     // [{id, boxes: [{page, x, y, w, h}], state}]
    this.selected = null;
    this.selectedPassage = null;
    this.zoom = 1;
    this.scale = 1;
    this.onRegionClick = () => {};
    this.onPassageClick = () => {};
    this.onComment = async () => false; // (passage, text, note) -> saved?
    this.anchors = {};      // hyperref anchor -> label, to trace a link in the PDF to its label
    this.onLinkHover = () => {}; // (label, rect on screen) while the pointer rests on a link
    this.onLinkLeave = () => {};
    this.macros = {};
    this.draft = { get: () => "", set: () => {} };
    this._token = 0;
    this._floating = null;  // the Comment button or the composer, if shown
    this._observer = new IntersectionObserver((entries) => this._onIntersect(entries), { root: this.el, rootMargin: "800px 0px" });
    this.el.addEventListener("mouseup", () => setTimeout(() => this._selectionEnded(), 0));
    this.el.addEventListener("keyup", (e) => { if (e.shiftKey) this._selectionEnded(); });
    this.el.addEventListener("click", (e) => this._pageClick(e));
    // Links in the PDF are found from the pointer position, so nothing is laid over the text
    // and selecting it works as before.
    this.el.addEventListener("mousemove", (e) => this._pointerMoved(e));
    this.el.addEventListener("mouseleave", () => this.onLinkLeave());
    this.el.addEventListener("scroll", () => this.onLinkLeave(), { passive: true });
    // While a drag is under way the text layers are marked "selecting": their end-of-content
    // element then covers the white space, so the selection stops at the text and does not
    // run on to the end of the page.
    this.el.addEventListener("mousedown", (e) => {
      if (!(e.target.closest && e.target.closest(".textLayer"))) return;
      for (const layer of this.el.querySelectorAll(".textLayer")) layer.classList.add("selecting");
      const done = () => {
        for (const layer of this.el.querySelectorAll(".textLayer.selecting")) layer.classList.remove("selecting");
        document.removeEventListener("mouseup", done, true);
      };
      document.addEventListener("mouseup", done, true);
    });
  }

  setMessage(text, detail) {
    this._token++;
    this.url = null;
    this.doc = null;
    this._clearPages();
    if (!this._composing()) this._hideFloating();
    this.pagesEl.replaceChildren(el("div", { class: "pdf-message" }, el("p", { text }), detail ? el("pre", { text: detail }) : null));
  }

  // Load a PDF. If one is already shown, the reading position is kept.
  async load(url) {
    if (url === this.url) return;
    const token = ++this._token;
    const anchor = this.doc ? this._anchor() : null;
    this.url = url;
    let doc;
    try {
      doc = await pdfjs.getDocument({ url }).promise;
    } catch (err) {
      if (token === this._token) this.setMessage("The PDF could not be loaded.", String(err.message || err));
      return;
    }
    if (token !== this._token) return;
    const sizes = await Promise.all(
      Array.from({ length: doc.numPages }, (_, i) => doc.getPage(i + 1).then((p) => {
        const v = p.getViewport({ scale: 1 });
        return [v.width, v.height];
      })));
    if (token !== this._token) return;
    this.doc = doc;
    this.sizes = sizes;
    this._layout();
    if (anchor) this._restore(anchor);
  }

  setZoom(zoom) {
    if (!this.doc) { this.zoom = zoom; return; }
    const anchor = this._anchor();
    this.zoom = zoom;
    this._layout();
    this._restore(anchor);
  }

  relayout() {
    if (!this.doc) return;
    const anchor = this._anchor();
    this._layout();
    this._restore(anchor);
  }

  _clearPages() {
    for (const p of this.pages) {
      this._observer.unobserve(p.el);
      if (p.task) p.task.cancel();
    }
    this.pages = [];
  }

  _layout() {
    this._clearPages();
    const width = this.el.clientWidth || this.el.parentElement.clientWidth || 900;
    const fit = (width - 48) / this.sizes[0][0];
    this.scale = Math.min(1.7, Math.max(0.5, fit)) * this.zoom;
    const nodes = [];
    this.sizes.forEach(([w, h], i) => {
      const canvas = el("canvas");
      const text = el("div", { class: "textLayer" });
      const overlay = el("div", { class: "overlay" });
      const page = el("div", { class: "page", "data-page": i + 1, style: `width:${w * this.scale}px;height:${h * this.scale}px;margin:${PAGE_GAP}px auto;--scale-factor:${this.scale}` }, canvas, text, overlay);
      this.pages.push({ n: i + 1, el: page, canvas, text, overlay, rendered: false, task: null });
      nodes.push(page);
    });
    // A composer being typed in survives a new layout untouched; a bare Comment button does not.
    if (!this._composing()) this._hideFloating();
    this.pagesEl.replaceChildren(...nodes);
    for (const p of this.pages) this._observer.observe(p.el);
    this._drawMarks();
  }

  _onIntersect(entries) {
    for (const entry of entries) {
      const p = this.pages[Number(entry.target.dataset.page) - 1];
      if (!p || p.el !== entry.target) continue;
      if (entry.isIntersecting) this._render(p);
      else this._release(p);
    }
  }

  async _render(p) {
    if (p.rendered || p.task || !this.doc) return;
    const doc = this.doc;
    const page = await doc.getPage(p.n);
    if (doc !== this.doc || p.rendered || p.task) return;
    const viewport = page.getViewport({ scale: this.scale });
    const ratio = window.devicePixelRatio || 1;
    p.canvas.width = Math.floor(viewport.width * ratio);
    p.canvas.height = Math.floor(viewport.height * ratio);
    p.task = page.render({ canvasContext: p.canvas.getContext("2d"), viewport, transform: ratio === 1 ? null : [ratio, 0, 0, ratio, 0, 0] });
    try {
      await p.task.promise;
      p.rendered = true;
      p.el.classList.add("rendered");
    } catch (_) { /* cancelled */ }
    p.task = null;
    if (!p.rendered || doc !== this.doc) return;
    // The text layer: invisible text placed exactly over the page image, so it can be selected.
    try {
      p.text.replaceChildren();
      await new pdfjs.TextLayer({ textContentSource: page.streamTextContent(), container: p.text, viewport }).render();
      p.text.append(el("div", { class: "endOfContent" }));
    } catch (_) { /* the page still shows; its text just cannot be selected */ }
    // The page's internal links, in PDF points from the top-left corner.
    try {
      const height = this.sizes[p.n - 1][1];
      const annotations = await page.getAnnotations({ intent: "display" });
      p.links = annotations
        .filter((a) => a.subtype === "Link" && typeof a.dest === "string" && a.rect)
        .map((a) => ({ x: a.rect[0], y: height - a.rect[3], w: a.rect[2] - a.rect[0], h: a.rect[3] - a.rect[1], dest: a.dest }));
    } catch (_) { p.links = []; }
  }

  _pointerMoved(e) {
    if (e.buttons) { this.onLinkLeave(); return; } // a selection is being dragged
    const node = e.target.closest && e.target.closest(".page");
    const p = node ? this.pages[Number(node.dataset.page) - 1] : null;
    if (!p || p.el !== node || !p.links || !p.links.length) { this.onLinkLeave(); return; }
    const r = node.getBoundingClientRect();
    const x = (e.clientX - r.left) / this.scale, y = (e.clientY - r.top) / this.scale;
    const link = p.links.find((l) => x >= l.x && x <= l.x + l.w && y >= l.y && y <= l.y + l.h);
    const label = link && this.anchors[link.dest];
    if (!label) { this.onLinkLeave(); return; }
    const s = this.scale;
    this.onLinkHover(label, { left: r.left + link.x * s, top: r.top + link.y * s, width: link.w * s, height: link.h * s, bottom: r.top + (link.y + link.h) * s });
  }

  // Pages far from the viewport give their memory back.
  _release(p) {
    if (p.task) { p.task.cancel(); p.task = null; }
    if (p.rendered) {
      p.canvas.width = 0;
      p.canvas.height = 0;
      p.rendered = false;
      p.el.classList.remove("rendered");
      p.text.replaceChildren();
    }
  }

  setRegions(regions, statusById, order, threadById) {
    this.regions = regions || {};
    this.statusById = statusById || {};
    this.threadById = threadById || {};
    this.order = order || Object.keys(this.regions);
    if (this.pages.length) this._drawMarks();
  }

  setPassages(passages, selectedId) {
    this.passages = passages || [];
    this.selectedPassage = selectedId || null;
    if (this.pages.length) this._drawMarks();
  }

  setSelected(id) {
    this.selected = id;
    for (const node of this.el.querySelectorAll(".region")) node.classList.toggle("selected", node.dataset.change === id);
  }

  setSelectedPassage(id) {
    this.selectedPassage = id;
    for (const node of this.el.querySelectorAll(".passage, .pmark")) node.classList.toggle("selected", node.dataset.threadId === id);
  }

  _drawMarks() {
    const s = this.scale;
    const perPage = new Map();
    const at = (n) => { if (!perPage.has(n)) perPage.set(n, { regions: [], passages: [] }); return perPage.get(n); };
    for (const id of this.order) for (const box of this.regions[id] || []) at(box.page).regions.push({ id, box });
    for (const passage of this.passages) for (const box of passage.boxes || []) at(box.page).passages.push({ passage, box });
    for (const p of this.pages) {
      const items = perPage.get(p.n) || { regions: [], passages: [] };
      const placed = [];
      const nodes = [];
      for (const item of items.regions) {
        const { box } = item;
        let lane = 0;
        const clash = (l) => placed.some((q) => q.lane === l && q.box.y < box.y + box.h && box.y < q.box.y + q.box.h);
        while (clash(lane)) lane++;
        placed.push({ lane, box });
        const node = el("div", {
          class: "region" + (item.id === this.selected ? " selected" : ""),
          "data-change": item.id,
          "data-status": this.statusById[item.id] || "proposed",
          "data-thread": this.threadById[item.id] || null,
          "data-lane": lane,
          style: `left:${box.x * s}px;top:${box.y * s}px;width:${box.w * s}px;height:${box.h * s}px;--lane:${lane}`,
        },
          lane === 0 ? el("div", { class: "band" }) : null,
          el("div", { class: "bar" }),
          el("div", { class: "badge", text: item.id }));
        node.querySelector(".bar").addEventListener("click", (e) => { e.stopPropagation(); this.onRegionClick(item.id); });
        node.querySelector(".badge").addEventListener("click", (e) => { e.stopPropagation(); this.onRegionClick(item.id); });
        nodes.push(node);
      }
      const marked = new Set();
      for (const { passage, box } of items.passages) {
        const selected = passage.id === this.selectedPassage ? " selected" : "";
        nodes.push(el("div", { class: "passage" + selected, "data-thread-id": passage.id, "data-thread": passage.state || null,
          style: `left:${box.x * s}px;top:${box.y * s}px;width:${box.w * s}px;height:${box.h * s}px` }));
        if (!marked.has(passage.id)) {
          marked.add(passage.id);
          const mark = el("div", { class: "pmark" + selected, "data-thread-id": passage.id, "data-thread": passage.state || null, title: "Comment on this passage",
            style: `top:${box.y * s - 2}px` }, passage.id);
          mark.addEventListener("click", (e) => { e.stopPropagation(); this.onPassageClick(passage.id); });
          nodes.push(mark);
        }
      }
      p.overlay.replaceChildren(...nodes);
    }
  }

  // A plain click on the page (no selection made): the change under it, else the passage under it.
  // Text that several changes touch cycles through them.
  _pageClick(event) {
    const pageEl = event.target.closest && event.target.closest(".page");
    if (!pageEl || event.target.closest(".bar, .badge, .pmark, .floating")) return;
    const selection = window.getSelection();
    if (selection && !selection.isCollapsed) return;
    const p = this.pages[Number(pageEl.dataset.page) - 1];
    if (!p) return;
    const rect = p.overlay.getBoundingClientRect();
    const x = event.clientX - rect.left, y = event.clientY - rect.top;
    const inside = (n) => x >= n.offsetLeft - 5 && x <= n.offsetLeft + n.offsetWidth + 5 && y >= n.offsetTop - 2 && y <= n.offsetTop + n.offsetHeight + 2;
    const here = [...new Set([...p.overlay.querySelectorAll(".region")].filter(inside).map((n) => n.dataset.change))];
    if (here.length) {
      const at = here.indexOf(this.selected);
      this.onRegionClick(at >= 0 && here.length > 1 ? here[(at + 1) % here.length] : (at >= 0 ? here[at] : here[0]));
      return;
    }
    const note = [...p.overlay.querySelectorAll(".passage")].find(inside);
    if (note) this.onPassageClick(note.dataset.threadId);
  }

  // ---- selecting text ---------------------------------------------------------------
  _composing() {
    return Boolean(this._floating && this._floating.dataset.testid === "passage-composer");
  }

  _selectionEnded() {
    if (this._composing()) return;
    const passage = this._selectedPassage();
    this._hideFloating();
    if (!passage) return;
    const button = el("button", { class: "floating comment-here", "data-testid": "passage-comment" }, "Comment");
    button.addEventListener("mousedown", (e) => e.preventDefault()); // keep the selection
    button.addEventListener("click", (e) => { e.stopPropagation(); this._compose(passage, button.style.top, button.style.left); });
    this._float(button, passage.end);
  }

  // The current text selection as a passage: quote and rectangles in PDF points, or null.
  _selectedPassage() {
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
    const range = selection.getRangeAt(0);
    const within = (node) => { const e = node.nodeType === 1 ? node : node.parentElement; return e && e.closest(".textLayer") && this.el.contains(e); };
    if (!within(range.startContainer) || !within(range.endContainer)) return null;
    const quote = selection.toString().replace(/\s+/g, " ").trim();
    if (!quote) return null;
    const pageRects = this.pages.map((p) => ({ p, r: p.el.getBoundingClientRect() }));
    const lines = [];
    let end = null;
    // Rectangles of the selected text itself. A range that runs from one page into the next also
    // contains the marks drawn over the first page (regions, badges); those are not text.
    const pieces = [];
    const top = range.commonAncestorContainer;
    const walker = document.createTreeWalker(top.nodeType === 1 ? top : top.parentElement, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const parent = node.parentElement;
      if (!parent || !parent.closest(".textLayer") || !range.intersectsNode(node)) continue;
      const part = document.createRange();
      part.setStart(node, node === range.startContainer ? range.startOffset : 0);
      part.setEnd(node, node === range.endContainer ? range.endOffset : node.textContent.length);
      for (const r of part.getClientRects()) pieces.push(r);
    }
    for (const r of pieces) {
      if (r.width < 1 || r.height < 1 || r.height > 70) continue;
      const cy = (r.top + r.bottom) / 2;
      const home = pageRects.find(({ r: pr }) => cy >= pr.top && cy <= pr.bottom);
      if (!home) continue;
      const box = { page: home.p.n, x: (r.left - home.r.left) / this.scale, y: (r.top - home.r.top) / this.scale, w: r.width / this.scale, h: r.height / this.scale };
      // pieces on the same typeset line become one rectangle
      const same = lines.find((b) => b.page === box.page && Math.abs((b.y + b.h / 2) - (box.y + box.h / 2)) < Math.max(b.h, box.h) / 2);
      if (same) {
        const x1 = Math.max(same.x + same.w, box.x + box.w), y1 = Math.max(same.y + same.h, box.y + box.h);
        same.x = Math.min(same.x, box.x); same.y = Math.min(same.y, box.y); same.w = x1 - same.x; same.h = y1 - same.y;
      } else {
        lines.push(box);
      }
      end = r;
    }
    if (!lines.length || !end) return null;
    lines.sort((a, b) => a.page - b.page || a.y - b.y || a.x - b.x);
    return { view: this.view, build: this.buildId, page: lines[0].page, quote, rects: lines, end };
  }

  _float(node, clientRect) {
    const pane = this.el.getBoundingClientRect();
    node.style.top = `${clientRect.bottom - pane.top + this.el.scrollTop + 6}px`;
    node.style.left = `${Math.max(8, Math.min(clientRect.right - pane.left + this.el.scrollLeft - 40, this.el.clientWidth - 384))}px`;
    this._floating = node;
    this.el.append(node);
  }

  _hideFloating() {
    if (this._floating) this._floating.remove();
    this._floating = null;
  }

  _compose(passage, top, left) {
    this._hideFloating();
    const box = el("textarea", { rows: 3, placeholder: "Ask about this passage, or keep a note or a calculation ($…$ is typeset)." });
    box.value = this.draft.get();
    const send = el("button", { class: "send", "data-testid": "passage-send", title: "Send to Claude (Cmd+Enter)" }, "Ask Claude");
    const keep = el("button", { class: "keep", "data-testid": "passage-note", title: "Keep as a note for yourself; Claude is not asked (Cmd+Shift+Enter)" }, "Save as note");
    const cancel = el("button", { "data-testid": "passage-cancel" }, "Cancel");
    const preview = el("div", { class: "preview", "data-testid": "passage-preview" });
    const show = () => {
      preview.hidden = !/[$\\*`]/.test(box.value);
      if (!preview.hidden) preview.replaceChildren(renderMessage(box.value, this.macros));
    };
    show();
    const quote = passage.quote.length > 160 ? passage.quote.slice(0, 160) + "…" : passage.quote;
    const node = el("div", { class: "floating composer", "data-testid": "passage-composer" },
      el("div", { class: "quote", text: `“${quote}”` }), box, preview, el("div", { class: "thread-actions" }, send, keep, cancel));
    node.style.top = top;
    node.style.left = left;
    let busy = false;
    const submit = async (note) => {
      const text = box.value.trim();
      if (!text || busy) return;
      busy = true;
      send.disabled = keep.disabled = true;
      const { end, ...anchor } = passage;
      const sent = await this.onComment(anchor, text, note);
      busy = false;
      send.disabled = keep.disabled = false;
      if (sent) {
        this.draft.set("");
        this._hideFloating();
        const selection = window.getSelection();
        if (selection) selection.removeAllRanges();
      }
    };
    box.addEventListener("input", () => { this.draft.set(box.value); show(); });
    box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit(e.shiftKey); }
      if (e.key === "Escape") { e.preventDefault(); this._hideFloating(); }
    });
    send.addEventListener("click", () => submit(false));
    keep.addEventListener("click", () => submit(true));
    cancel.addEventListener("click", () => this._hideFloating());
    for (const type of ["mouseup", "click", "keyup"]) node.addEventListener(type, (e) => e.stopPropagation());
    this._floating = node;
    this.el.append(node);
    box.focus();
  }

  // Escape: drop the selection and the Comment button (not a composer with text in it).
  dismissSelection() {
    if (this._floating && this._floating.dataset.testid === "passage-comment") {
      this._hideFloating();
      const selection = window.getSelection();
      if (selection) selection.removeAllRanges();
      return true;
    }
    return false;
  }

  // ---- positions ---------------------------------------------------------------------
  _firstRegion(id) {
    return this.el.querySelector(`.region[data-change="${CSS.escape(id)}"]`);
  }

  hasChange(id) {
    return Boolean((this.regions[id] || []).length);
  }

  _scrollToNode(node, offset) {
    if (!node) return false;
    const top = node.getBoundingClientRect().top - this.el.getBoundingClientRect().top + this.el.scrollTop;
    const want = offset === undefined || offset === null ? this.el.clientHeight * 0.25 : offset;
    this.el.scrollTop = Math.max(0, top - want);
    return true;
  }

  // Bring a change into view. `offset` is where its top should sit, in px from the top of the pane.
  scrollToChange(id, offset) {
    return this._scrollToNode(this._firstRegion(id), offset);
  }

  scrollToPassage(id) {
    return this._scrollToNode(this.el.querySelector(`.passage[data-thread-id="${CSS.escape(id)}"]`));
  }

  // Bring a place on a page into view: `box` in PDF points, or just the top of the page.
  scrollToBox(pageNumber, box) {
    const p = this.pages[pageNumber - 1];
    if (!p) return false;
    const top = p.el.getBoundingClientRect().top - this.el.getBoundingClientRect().top + this.el.scrollTop;
    this.el.scrollTop = Math.max(0, top + (box ? box.y * this.scale : 0) - this.el.clientHeight * 0.25);
    if (box) {
      const flash = el("div", { class: "flash", style: `left:${box.x * this.scale}px;top:${box.y * this.scale}px;width:${box.w * this.scale}px;height:${box.h * this.scale}px` });
      p.overlay.append(flash);
      setTimeout(() => flash.remove(), 1600);
    }
    return true;
  }

  // The change closest to the middle of the pane, with where its top sits.
  changeNearCentre() {
    const pane = this.el.getBoundingClientRect();
    const middle = pane.top + pane.height / 2;
    let best = null;
    for (const node of this.el.querySelectorAll(".region")) {
      const r = node.getBoundingClientRect();
      if (r.bottom < pane.top || r.top > pane.bottom) continue;
      const distance = Math.abs((r.top + r.bottom) / 2 - middle);
      if (!best || distance < best.distance) best = { id: node.dataset.change, offset: r.top - pane.top, distance };
    }
    return best;
  }

  // Reading position as a page and a fraction of it, for when no change is in sight.
  position() {
    const pane = this.el.getBoundingClientRect();
    for (const p of this.pages) {
      const r = p.el.getBoundingClientRect();
      if (r.bottom > pane.top + 1) return { page: p.n, fraction: (pane.top - r.top) / r.height };
    }
    return { page: 1, fraction: 0 };
  }

  scrollToPosition(pos) {
    const p = this.pages[Math.min(pos.page, this.pages.length) - 1];
    if (!p) return;
    const top = p.el.getBoundingClientRect().top - this.el.getBoundingClientRect().top + this.el.scrollTop;
    this.el.scrollTop = top + pos.fraction * p.el.offsetHeight;
  }

  _anchor() {
    return { change: this.changeNearCentre(), position: this.position() };
  }

  _restore(anchor) {
    if (anchor.change && this.scrollToChange(anchor.change.id, anchor.change.offset)) return;
    this.scrollToPosition(anchor.position);
  }
}
