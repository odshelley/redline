// Everything the page asks of the server.
// Tell the server about a problem in the page, so it can be looked into. Best effort.
export function report(message, where) {
  try {
    fetch("/api/client-log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: String(message), where: String(where || ""), agent: navigator.userAgent }),
      keepalive: true,
    }).catch(() => {});
  } catch (_) { /* nothing more to do */ }
}

async function call(method, url, body) {
  let response;
  try {
    response = await fetch(url, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    throw new Error(`the server did not answer (${err.message})`);
  }
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const data = await response.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data);
    } catch (_) { /* keep the status text */ }
    if (method !== "GET") report(`${method} ${url} -> ${response.status}: ${detail}`, "api");
    throw new Error(detail);
  }
  return response.json();
}

const enc = encodeURIComponent;

export const api = {
  getReviews: () => call("GET", "/api/reviews"),
  getProjects: () => call("GET", "/api/projects"),
  openPaper: (path) => call("POST", "/api/open", { path }),
  getSettings: () => call("GET", "/api/settings"),
  setAutoAnswer: (on) => call("PUT", "/api/settings", { auto_answer: on }),
  getReview: (key) => call("GET", `/api/reviews/${enc(key)}`),
  decide: (key, cid, status, version) => call("POST", `/api/reviews/${enc(key)}/changes/${enc(cid)}/decision`, { status, version }),
  rebuild: (key) => call("POST", `/api/reviews/${enc(key)}/build`),
  rebase: (key) => call("POST", `/api/reviews/${enc(key)}/rebase`),
  applyPreview: (key) => call("GET", `/api/reviews/${enc(key)}/apply/preview`),
  apply: (key, ids) => call("POST", `/api/reviews/${enc(key)}/apply`, { ids }),
  macros: (key) => call("GET", `/api/reviews/${enc(key)}/macros`),
  comment: (key, change, text, note) => call("POST", `/api/reviews/${enc(key)}/threads`, { change, text, note: Boolean(note) }),
  commentPassage: (key, passage, text, note) => call("POST", `/api/reviews/${enc(key)}/threads`, { passage, text, note: Boolean(note) }),
  say: (key, tid, text, note) => call("POST", `/api/reviews/${enc(key)}/threads/${enc(tid)}/messages`, { author: "user", text, note: Boolean(note) }),
  editNote: (key, tid, mid, text) => call("PUT", `/api/reviews/${enc(key)}/threads/${enc(tid)}/messages/${enc(mid)}`, { text }),
  keepAsNote: (key, tid, mid) => call("POST", `/api/reviews/${enc(key)}/threads/${enc(tid)}/messages/${enc(mid)}/keep`),
  deleteNote: (key, tid, mid) => call("DELETE", `/api/reviews/${enc(key)}/threads/${enc(tid)}/messages/${enc(mid)}`),
  labels: (key, view) => call("GET", `/api/reviews/${enc(key)}/labels?view=${enc(view)}`),
  label: (key, view, label) => call("GET", `/api/reviews/${enc(key)}/labels/${enc(label)}?view=${enc(view)}`),
  equation: (key, view, label) => call("GET", `/api/reviews/${enc(key)}/equations/${enc(label)}?view=${enc(view)}`),
  anchors: (key, view) => call("GET", `/api/reviews/${enc(key)}/anchors?view=${enc(view)}`),
  seen: (key, tid) => call("POST", `/api/reviews/${enc(key)}/threads/${enc(tid)}/seen`),
  resolveThread: (key, tid, resolved) => call("POST", `/api/reviews/${enc(key)}/threads/${enc(tid)}/resolve`, { resolved }),
  pdfUrl: (key, view, stamp) => `/api/reviews/${enc(key)}/pdf/${view}?b=${enc(stamp)}`,
};

// Live updates. The browser reconnects by itself if the server restarts.
export function onEvent(fn, onOpen) {
  const source = new EventSource("/api/events");
  source.onmessage = (e) => fn(JSON.parse(e.data));
  if (onOpen) source.onopen = () => onOpen();
  return () => source.close();
}

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child);
  }
  return node;
}
