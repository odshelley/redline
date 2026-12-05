// Text rendering for the panel: LaTeX accents in prose, mathematics through KaTeX,
// and a small safe subset of Markdown for thread messages. Everything is built as
// DOM nodes; text from a message is never inserted as HTML.
import { el } from "./api.js";

const ACCENTS = { "'": "́", "`": "̀", '"': "̈", "^": "̂", "~": "̃", "c": "̧" };
const MATH = /(\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|\$(?:\\.|[^$\\])+?\$)/;
const MATH_OR_CODE = /(\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|\$(?:\\.|[^$\\])+?\$|`[^`\n]+`)/;
const LIST = /^\s*(?:[-*]|\d+\.)\s+/;

function prose(text) {
  return text
    .replace(/\\(['`"^~])\{?([A-Za-z])\}?/g, (_, a, ch) => (ch + ACCENTS[a]).normalize("NFC"))
    .replace(/\\c\{([A-Za-z])\}/g, (_, ch) => (ch + ACCENTS.c).normalize("NFC"))
    .replace(/\\(?:emph|textit|textbf|texttt)\{([^{}]*)\}/g, "$1")
    .replace(/([^\\])~/g, "$1 ");
}

// Text-mode LaTeX in prose, outside mathematics: L\'evy -> Lévy.
export function plainTex(text) {
  return text.split(MATH).map((part, i) => (i % 2 ? part : prose(part))).join("");
}

export function renderMath(node, macros) {
  if (!window.renderMathInElement) return;
  try {
    window.renderMathInElement(node, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "\\[", right: "\\]", display: true },
        { left: "$", right: "$", display: false },
        { left: "\\(", right: "\\)", display: false },
      ],
      macros: { ...macros },
      throwOnError: false,
      strict: false,
    });
  } catch (_) { /* leave the source text as it is */ }
}

const REF = /(\\(?:eq|c|C|auto)?ref\{[^{}]+\})/;

// Prose with \ref{label} in it: each known label becomes a link showing its number.
function words(text, parent, labels) {
  text.split(REF).forEach((part, i) => {
    if (!part) return;
    if (i % 2 === 0) { parent.append(document.createTextNode(prose(part))); return; }
    const eq = part.startsWith("\\eqref");
    part.slice(part.indexOf("{") + 1, -1).split(",").map((k) => k.trim()).forEach((key, n) => {
      if (n) parent.append(document.createTextNode(", "));
      const known = labels && labels[key];
      if (!known) { parent.append(document.createTextNode(key)); return; }
      parent.append(el("a", { class: "ref", "data-label": key, title: `Go to ${key}`, text: eq ? `(${known.number})` : known.number }));
    });
  });
}

function emphasis(text, parent, labels) {
  text.split(/(\*\*[^*\n]+\*\*|\*[^*\s][^*\n]*\*)/).forEach((part, i) => {
    if (!part) return;
    if (i % 2 === 0) { words(part, parent, labels); return; }
    const node = el(part.startsWith("**") ? "strong" : "em");
    words(part.startsWith("**") ? part.slice(2, -2) : part.slice(1, -1), node, labels);
    parent.append(node);
  });
}

const DISPLAY = /(\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\])/g;
const STASHED = /(\u0000\d+\u0000)/;

function inline(text, parent, stash, labels) {
  // Display mathematics was set aside before the text was cut into blocks; put it back whole.
  text.split(STASHED).forEach((chunk, n) => {
    if (!chunk) return;
    if (n % 2) { parent.append(document.createTextNode(stash[Number(chunk.slice(1, -1))])); return; }
    // Mathematics and code are set aside first, so their * and _ are never read as emphasis.
    chunk.split(MATH_OR_CODE).forEach((part, i) => {
      if (!part) return;
      if (i % 2 === 0) emphasis(part, parent, labels);
      else if (part.startsWith("`")) parent.append(el("code", { text: part.slice(1, -1) }));
      else parent.append(document.createTextNode(part));
    });
  });
}

// A thread message: paragraphs, **bold**, *italic*, `code`, fenced code, lists, mathematics.
export function renderMessage(text, macros, labels) {
  const holder = el("div", { class: "md" });
  // A display formula may run over several lines, some starting with "-" or "+". Take each
  // one out as a unit first, so its lines are never read as list items or paragraph breaks.
  const stash = [];
  text = text.replace(/\r\n/g, "\n").replace(/\u0000/g, "").replace(DISPLAY, (m) => { stash.push(m); return `\u0000${stash.length - 1}\u0000`; });
  const lines = text.split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^```/.test(line)) {
      const body = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) body.push(lines[i++]);
      i++;
      holder.append(el("pre", { class: "code" }, el("code", { text: body.join("\n") })));
    } else if (!line.trim()) {
      i++;
    } else if (LIST.test(line)) {
      const list = el(/^\s*\d+\./.test(line) ? "ol" : "ul");
      while (i < lines.length && LIST.test(lines[i])) {
        const li = el("li");
        inline(lines[i].replace(LIST, ""), li, stash, labels);
        list.append(li);
        i++;
      }
      holder.append(list);
    } else {
      const buffer = [];
      while (i < lines.length && lines[i].trim() && !/^```/.test(lines[i]) && !LIST.test(lines[i])) buffer.push(lines[i++]);
      const p = el("p");
      inline(buffer.join("\n"), p, stash, labels);
      holder.append(p);
    }
  }
  renderMath(holder, macros);
  return holder;
}
