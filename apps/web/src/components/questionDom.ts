/**
 * A question with Markdown drawn through the DOM, for the MCP forms that do not run React (2026-12-04): fenced code
 * blocks with their language, inline code, bold, italic, lists, tables, quotes and headings, and formulas as in
 * mathDom. Same rules as the web app: elements are created one by one, text goes in as text nodes, nothing is ever
 * parsed as HTML, links stay text, and no picture is ever loaded.
 */

import { parseBlocks } from "./markdownBlocks";
import { renderMathText } from "./mathDom";

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*|__[^_\n]+__)|(\*[^*\s][^*\n]*\*|_[^_\s\\$][^_\n\\$]*_)/;

function h(tag: string, children: Node[] = [], cls?: string): HTMLElement {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const c of children) e.appendChild(c);
  return e;
}

function text(t: string): Node {
  const span = document.createElement("span");
  renderMathText(span, t);
  return span;
}

function inline(source: string): Node[] {
  const out: Node[] = [];
  let rest = source;
  while (rest) {
    const m = INLINE.exec(rest);
    if (!m) {
      out.push(text(rest));
      break;
    }
    if (m.index > 0) out.push(text(rest.slice(0, m.index)));
    const token = m[0];
    if (m[1]) out.push(h("code", [document.createTextNode(token.slice(1, -1))]));
    else if (m[2]) out.push(h("strong", inline(token.slice(2, -2))));
    else out.push(h("em", inline(token.slice(1, -1))));
    rest = rest.slice(m.index + token.length);
  }
  return out;
}

/** True when the question has Markdown blocks; plain questions keep their old look (line breaks kept). */
export function isRich(source: string): boolean {
  return parseBlocks(source).some((b) => b.kind !== "p" && b.kind !== "math");
}

export function hasCode(source: string): boolean {
  return parseBlocks(source).some((b) => b.kind === "code");
}

export function renderQuestion(target: Element, source: string): void {
  if (!isRich(source)) {
    renderMathText(target, source);
    return;
  }
  target.textContent = "";
  target.classList.add("q-md");
  for (const b of parseBlocks(source)) {
    switch (b.kind) {
      case "h":
        target.appendChild(h("p", [h("strong", inline(b.text))]));
        break;
      case "code": {
        const pre = h("pre", [h("code", [document.createTextNode(b.text)])], "md-code");
        pre.setAttribute("aria-label", b.lang ? `${b.lang} code` : "Code");
        target.appendChild(pre);
        break;
      }
      case "list": {
        const list = h(b.ordered ? "ol" : "ul");
        if (b.ordered && b.start !== 1) list.setAttribute("start", String(b.start));
        for (const it of b.items) {
          const li = h("li", inline(it.text));
          if (it.depth) li.style.marginLeft = `${it.depth * 1.25}em`;
          list.appendChild(li);
        }
        target.appendChild(list);
        break;
      }
      case "quote":
        target.appendChild(h("blockquote", b.lines.map((l) => h("p", inline(l)))));
        break;
      case "table": {
        const head = h("tr", b.head.map((c) => h("th", inline(c))));
        const rows = b.rows.map((r) => h("tr", r.map((c) => h("td", inline(c)))));
        target.appendChild(h("div", [h("table", [h("thead", [head]), h("tbody", rows)])], "table-wrap"));
        break;
      }
      case "hr":
        target.appendChild(h("hr"));
        break;
      case "math": {
        const p = h("p");
        renderMathText(p, `${b.delims[0]}${b.tex}${b.delims[1]}`);
        target.appendChild(p);
        break;
      }
      default: {
        const p = h("p");
        b.lines.forEach((l, i) => {
          if (i > 0) p.appendChild(h("br"));
          for (const n of inline(l)) p.appendChild(n);
        });
        target.appendChild(p);
      }
    }
  }
}

const INDENT = "  ";

/**
 * A code answer box (2026-12-04): monospace, Tab indents the line or the selected lines, Shift+Tab takes the indent
 * back, Esc then Tab leaves the box. Returns a function that turns it off again.
 */
export function codeBox(box: HTMLTextAreaElement): () => void {
  let escaped = false;
  box.classList.add("code-answer");
  box.spellcheck = false;
  const keys = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      escaped = true;
      return;
    }
    if (e.key !== "Tab" || e.ctrlKey || e.altKey || e.metaKey) {
      escaped = false;
      return;
    }
    if (escaped) {
      escaped = false;
      return;
    }
    e.preventDefault();
    const { value, selectionStart: start, selectionEnd: end } = box;
    const from = value.lastIndexOf("\n", start - 1) + 1;
    if (!e.shiftKey && (start === end || !value.slice(start, end).includes("\n"))) {
      box.value = value.slice(0, start) + INDENT + value.slice(end);
      box.setSelectionRange(start + INDENT.length, start + INDENT.length);
    } else {
      const lines = value.slice(from, end).split("\n");
      const block = lines
        .map((l) => (e.shiftKey ? l.slice(l.startsWith(INDENT) ? INDENT.length : l.startsWith(" ") || l.startsWith("\t") ? 1 : 0) : INDENT + l))
        .join("\n");
      box.value = value.slice(0, from) + block + value.slice(end);
      box.setSelectionRange(from, from + block.length);
    }
    box.dispatchEvent(new Event("input", { bubbles: true })); // the form saves and updates as if typed
  };
  box.addEventListener("keydown", keys);
  return () => {
    box.removeEventListener("keydown", keys);
    box.classList.remove("code-answer");
    box.spellcheck = true;
  };
}
