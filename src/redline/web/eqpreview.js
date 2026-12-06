// A preview of a displayed equation, shown while a reference to it is hovered: in a reply,
// in a reason, or on a link in the PDF itself. The preview is the typeset display cut out
// of the PDF on screen, equation number included, so it looks exactly as in the paper.
import { api, el } from "./api.js";

const PAD = 5;           // points of page kept around the display
const SHOW_AFTER = 120;  // ms the pointer must rest before the preview appears
const MAX_WIDTH = 0.9;   // of the window

export class EquationPreview {
  constructor() {
    this.tip = el("div", { class: "eq-preview" });
    this.tip.hidden = true;
    document.body.append(this.tip);
    this.found = new Map();  // `${key}|${view}|${build}|${label}` -> Promise<{box, number} | null>
    this.context = () => null; // () => {key, view, build, doc}: the document on screen
    this._timer = null;
    this._shown = null;      // the label whose preview is up, or about to be
    this._token = 0;
  }

  // The pointer rests on a reference to `label`; `rect` is the reference's box on screen.
  hover(label, rect) {
    if (this._shown === label && !this.tip.hidden) { this._place(rect); return; }
    this.leave();
    this._shown = label;
    const token = ++this._token;
    this._timer = setTimeout(() => this._show(label, rect, token), SHOW_AFTER);
  }

  leave() {
    clearTimeout(this._timer);
    this._timer = null;
    this._shown = null;
    this._token++;
    this.tip.hidden = true;
    this.tip.replaceChildren();
  }

  async _show(label, rect, token) {
    const ctx = this.context();
    if (!ctx || !ctx.doc) return;
    const id = `${ctx.key}|${ctx.view}|${ctx.build}|${label}`;
    if (!this.found.has(id)) this.found.set(id, api.equation(ctx.key, ctx.view, label).catch(() => null));
    const info = await this.found.get(id);
    if (token !== this._token || !info || !info.box) return;
    const canvas = await this._crop(ctx.doc, info.box);
    if (token !== this._token || !canvas) return;
    this.tip.replaceChildren(canvas);
    this.tip.hidden = false;
    this._place(rect);
  }

  // Render the box (PDF points, top-left origin) and a little margin into a canvas.
  async _crop(doc, box) {
    let page;
    try { page = await doc.getPage(box.page); } catch (_) { return null; }
    const w = box.w + 2 * PAD, h = box.h + 2 * PAD;
    const shown = Math.min(1.6, (window.innerWidth * MAX_WIDTH - 24) / w); // CSS px per point
    const ratio = window.devicePixelRatio || 1;
    const scale = shown * ratio;
    const canvas = el("canvas");
    canvas.width = Math.ceil(w * scale);
    canvas.height = Math.ceil(h * scale);
    canvas.style.width = `${w * shown}px`;
    canvas.style.height = `${h * shown}px`;
    const viewport = page.getViewport({ scale });
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    try {
      await page.render({ canvasContext: ctx, viewport, transform: [1, 0, 0, 1, -(box.x - PAD) * scale, -(box.y - PAD) * scale] }).promise;
    } catch (_) { return null; }
    return canvas;
  }

  // Below the reference if it fits, otherwise above; kept inside the window.
  _place(rect) {
    const tip = this.tip;
    const gap = 8;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let left = Math.min(Math.max(8, rect.left + rect.width / 2 - tw / 2), window.innerWidth - tw - 8);
    let top = rect.bottom + gap;
    if (top + th > window.innerHeight - 8) top = Math.max(8, rect.top - gap - th);
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }
}
