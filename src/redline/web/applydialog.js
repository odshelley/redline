// "Apply approved": show what would be applied, confirm, apply, report.
import { api, el } from "./api.js";
import { plainTex, renderMath } from "./panel.js";

export function openApplyDialog(key, detail, onDone) {
  const byId = new Map(detail.changes.map((c) => [c.id, c]));
  const content = el("div", { class: "dialog-body" }, el("p", { class: "muted", text: "Checking what can be applied…" }));
  const confirm = el("button", { class: "primary", "data-testid": "apply-confirm", disabled: true }, "Apply");
  const close = el("button", { "data-testid": "apply-close" }, "Cancel");
  const dialog = el("dialog", { class: "apply-dialog", "data-testid": "apply-dialog" },
    el("h2", { text: "Apply approved changes" }), content, el("div", { class: "dialog-actions" }, close, confirm));
  document.body.append(dialog);
  let applied = false;
  const finish = () => { dialog.close(); dialog.remove(); onDone(applied); };
  close.addEventListener("click", finish);
  dialog.addEventListener("cancel", (e) => { e.preventDefault(); if (!confirm.dataset.busy) finish(); });
  dialog.showModal();

  const where = (id) => { const node = el("span", { text: plainTex(byId.get(id)?.where || "") }); renderMath(node, {}); return node; };
  const row = (id) => el("li", {}, el("strong", { text: id }), " ", where(id));

  api.applyPreview(key).then((p) => {
    if (p.drift) {
      content.replaceChildren(el("p", { class: "error", text: "The source file has changed since this review was built. Close this and use Rebase first." }));
      return;
    }
    const nodes = [];
    if (p.applicable.length) {
      nodes.push(el("p", {}, p.applicable.length === 1 ? "This approved change will be written to " : `These ${p.applicable.length} approved changes will be written to `, el("code", { text: detail.review.main }), ". A backup is made first, and the result must compile."));
      nodes.push(el("ul", { class: "applicable" }, ...p.applicable.map(row)));
    } else {
      nodes.push(el("p", { text: "No approved change can be applied right now." }));
    }
    if (p.blocked.length) {
      nodes.push(el("div", { "data-testid": "blocked", class: "blocked" },
        el("p", { text: "Held back, because they only fit after a change you have not approved:" }),
        el("ul", {}, ...p.blocked.map((b) => el("li", {}, el("strong", { text: b.id }), " ", where(b.id),
          b.depends_on.length ? el("span", { class: "muted", text: ` (depends on ${b.depends_on.join(", ")})` }) : el("span", { class: "muted", text: ` (${b.reason})` }))))));
    }
    content.replaceChildren(...nodes);
    if (!p.applicable.length) return;
    confirm.textContent = `Apply ${p.applicable.length} change${p.applicable.length === 1 ? "" : "s"}`;
    confirm.disabled = false;
    confirm.addEventListener("click", async () => {
      confirm.disabled = true;
      confirm.dataset.busy = "1";
      close.disabled = true;
      const result = el("div", { "data-testid": "apply-result", class: "result" }, el("p", { class: "muted", text: "Checking that the result compiles, then writing the file. This can take a minute…" }));
      content.append(result);
      let outcome;
      try {
        outcome = await api.apply(key, p.applicable);
      } catch (err) {
        outcome = { ok: false, unknown: true, error: err.message };
      }
      delete confirm.dataset.busy;
      close.disabled = false;
      close.textContent = "Close";
      confirm.remove();
      if (outcome.ok) {
        applied = true;
        result.replaceChildren(el("p", { class: "ok", text: `Applied ${outcome.applied.join(", ")}.` }), el("p", {}, "The backup of the previous file is at ", el("code", { text: outcome.backup }), "."));
      } else {
        const headline = outcome.unknown
          ? "The request did not complete, so it is not known whether the file was written. Close this and check the review."
          : "Nothing was written.";
        result.replaceChildren(el("p", { class: "error", text: headline }), el("pre", { text: outcome.error || "unknown error" }));
      }
    });
  }).catch((err) => {
    content.replaceChildren(el("p", { class: "error", text: `Could not check: ${err.message}` }));
  });
}
