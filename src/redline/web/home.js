import { api, el, onEvent } from "./api.js";

export function renderHome(root) {
  document.title = "Redline";
  const list = el("div", { class: "home-list" });
  const papers = el("div", { class: "papers" }, el("p", { class: "muted", text: "Looking for papers…" }));
  const filter = el("input", { type: "search", class: "paper-filter", "data-testid": "paper-filter", placeholder: "Find a paper or a project" });
  const auto = el("input", { type: "checkbox", "data-testid": "auto-switch" });
  const autoNote = el("span", { class: "muted small" });
  root.append(el("div", { class: "home" },
    el("h1", { text: "Redline" }),
    el("label", { class: "auto-switch" }, auto, " Answer my comments with Claude when no Claude session is open ", autoNote),
    el("h2", { text: "Reviews" }), list,
    el("div", { class: "papers-head" }, el("h2", { text: "Papers" }), filter),
    papers));

  let found = [];
  let opening = false;

  async function loadReviews() {
    let reviews;
    try {
      reviews = await api.getReviews();
    } catch (err) {
      list.replaceChildren(el("p", { class: "error", text: `Could not load reviews: ${err.message}` }));
      return;
    }
    if (!reviews.length) {
      list.replaceChildren(el("p", { class: "muted", text: "No reviews yet. Open a paper below, or ask a Claude session to review one." }));
      return;
    }
    const groups = new Map();
    for (const r of reviews) {
      const name = r.project || "Other";
      if (!groups.has(name)) groups.set(name, []);
      groups.get(name).push(r);
    }
    const nodes = [];
    for (const [project, items] of groups) {
      nodes.push(el("h3", { text: project }));
      for (const r of items) nodes.push(card(r));
    }
    list.replaceChildren(...nodes);
  }

  function card(r) {
    if (r.error) {
      return el("div", { class: "card broken" }, el("strong", { text: r.title }), el("span", { class: "error", text: r.error }));
    }
    const c = r.counts;
    const total = c.proposed + c.approved + c.rejected + c.applied;
    const bits = total ? [`${c.proposed} undecided`] : ["reading"];
    if (c.approved) bits.push(`${c.approved} approved, not applied`);
    if (c.rejected) bits.push(`${c.rejected} rejected`);
    if (c.applied) bits.push(`${c.applied} applied`);
    if (r.conflicts) bits.push(`${r.conflicts} in conflict`);
    if (r.threads && r.threads.waiting) bits.push(`${r.threads.waiting} waiting for Claude`);
    if (r.threads && r.threads.answered) bits.push(`${r.threads.answered} answered by Claude`);
    if (r.build === "failed") bits.push("build failed");
    return el("a", { class: "card", href: `#/review/${encodeURIComponent(r.key)}`, "data-testid": "review-card", "data-key": r.key },
      el("strong", { text: r.title }),
      el("span", { class: "counts", text: bits.join(" · ") }),
      el("span", { class: "muted path", text: r.main }));
  }

  // Papers in the project folders. Clicking one opens it for reading: its review if it has one, a new one if not.
  function drawPapers() {
    const q = filter.value.trim().toLowerCase();
    const nodes = [];
    for (const project of found) {
      const hit = (p) => !q || project.project.toLowerCase().includes(q) || p.where.toLowerCase().includes(q);
      const shown = project.papers.filter(hit);
      if (!shown.length) continue;
      const rows = shown.map((p) => {
        const reviews = p.reviews || [];
        return el("a", { class: "paper", "data-testid": "paper", "data-path": p.path, title: p.path, onclick: () => open(p) },
          el("span", { class: "name", text: p.where }),
          reviews.length ? el("span", { class: "muted small", text: reviews.length === 1 ? "has a review" : `${reviews.length} reviews` }) : null,
          el("span", { class: "muted small when", text: new Date(p.modified * 1000).toLocaleDateString() }));
      });
      nodes.push(el("details", { class: "project", open: Boolean(q) || found.length <= 6 || shown.some((p) => (p.reviews || []).length) },
        el("summary", {}, project.project, el("span", { class: "muted small", text: `  ${shown.length} paper${shown.length === 1 ? "" : "s"}${project.more ? ` (+${project.more} older)` : ""}` })),
        ...rows));
    }
    papers.replaceChildren(...(nodes.length ? nodes : [el("p", { class: "muted", text: found.length ? "Nothing matches." : "No LaTeX papers found in the project folders." })]));
  }

  async function open(p) {
    if (opening) return;
    opening = true;
    try {
      const answer = await api.openPaper(p.path);
      location.hash = `#/review/${encodeURIComponent(answer.key)}`;
    } catch (err) {
      papers.prepend(el("p", { class: "error", text: `Could not open ${p.name}: ${err.message}` }));
    } finally {
      opening = false;
    }
  }

  async function loadPapers() {
    try {
      found = await api.getProjects();
      drawPapers();
    } catch (err) {
      papers.replaceChildren(el("p", { class: "error", text: `Could not list papers: ${err.message}` }));
    }
  }

  async function loadSettings() {
    try {
      const s = await api.getSettings();
      auto.checked = s.auto_answer;
      autoNote.textContent = s.auto_answer ? "(each answer is a short Claude run that can only read the paper's folder; Redline posts what it returns)" : "";
    } catch (_) { /* leave the switch as it is */ }
  }

  auto.addEventListener("change", async () => {
    try {
      await api.setAutoAnswer(auto.checked);
    } catch (_) { /* shown by the reload below */ }
    loadSettings();
  });
  filter.addEventListener("input", drawPapers);

  loadReviews();
  loadPapers();
  loadSettings();
  const stop = onEvent(() => loadReviews());
  return stop;
}
