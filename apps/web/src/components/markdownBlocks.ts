/**
 * Markdown split into blocks (paragraphs, headings, code, lists, quotes, tables, display formulas, rules): plain
 * data, no React and no DOM, shared by the web app's Markdown and the MCP forms' question renderer (2026-12-04).
 */

export type Block =
  | { kind: "p"; lines: string[] }
  | { kind: "h"; level: number; text: string }
  | { kind: "code"; lang: string; text: string }
  | { kind: "list"; ordered: boolean; start: number; items: { text: string; depth: number }[] }
  | { kind: "quote"; lines: string[] }
  | { kind: "table"; head: string[]; rows: string[][] }
  | { kind: "math"; tex: string; delims: [string, string] }
  | { kind: "hr" };

const FENCE = /^\s*(```|~~~)\s*([\w+#.-]*)\s*$/;
const HEADING = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
const BULLET = /^(\s*)[-*+]\s+(.*)$/;
const NUMBERED = /^(\s*)(\d{1,9})[.)]\s+(.*)$/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
/** A display formula starting a line: `\[` or `$$`. */
const MATH_OPEN = /^\s*(\\\[|\$\$)/;
const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function cells(line: string): string[] {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|")) s = s.slice(0, -1);
  return s.split("|").map((c) => c.trim());
}

export function parseBlocks(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i]!;
    if (!line.trim()) {
      i++;
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !lines[i]!.trim().startsWith(fence[1]!)) body.push(lines[i++]!);
      i++;
      blocks.push({ kind: "code", lang: fence[2] ?? "", text: body.join("\n") });
      continue;
    }
    const open = MATH_OPEN.exec(line);
    if (open) {
      const close = open[1] === "$$" ? "$$" : "\\]";
      const first = line.slice(open.index + open[0].length);
      const body: string[] = [];
      let rest = first;
      let j = i;
      // Up to the closing delimiter; text after it on that line stays a paragraph line.
      for (;;) {
        const end = rest.indexOf(close);
        if (end >= 0) {
          body.push(rest.slice(0, end));
          rest = rest.slice(end + close.length);
          break;
        }
        body.push(rest);
        j++;
        if (j >= lines.length) {
          rest = "";
          j = -1;
          break;
        }
        rest = lines[j]!;
      }
      if (j >= 0) {
        blocks.push({ kind: "math", tex: body.join("\n"), delims: [open[1]!, close] });
        if (rest.trim()) lines[j] = rest;
        else j++;
        i = j;
        continue;
      }
      // Never closed: an ordinary line.
    }
    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ kind: "h", level: heading[1]!.length, text: heading[2]! });
      i++;
      continue;
    }
    if (RULE.test(line)) {
      blocks.push({ kind: "hr" });
      i++;
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]!)) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i]!.includes("|") && lines[i]!.trim()) rows.push(cells(lines[i++]!));
      blocks.push({ kind: "table", head, rows });
      continue;
    }
    if (line.trimStart().startsWith(">")) {
      const quote: string[] = [];
      while (i < lines.length && lines[i]!.trimStart().startsWith(">")) quote.push(lines[i++]!.trimStart().replace(/^>\s?/, ""));
      blocks.push({ kind: "quote", lines: quote });
      continue;
    }
    const bullet = BULLET.exec(line);
    const numbered = NUMBERED.exec(line);
    if (bullet || numbered) {
      const ordered = !bullet;
      const items: { text: string; depth: number }[] = [];
      while (i < lines.length) {
        const l = lines[i]!;
        const m = ordered ? NUMBERED.exec(l) : BULLET.exec(l);
        const other = ordered ? BULLET.exec(l) : NUMBERED.exec(l);
        if (m) {
          const text = ordered ? m[3]! : m[2]!;
          items.push({ text, depth: Math.min(Math.floor(m[1]!.length / 2), 3) });
        } else if (other && other[1]!.length > 0) {
          items.push({ text: ordered ? other[2]! : other[3]!, depth: Math.min(Math.floor(other[1]!.length / 2), 3) || 1 });
        } else if (l.trim() && /^\s{2,}/.test(l) && items.length) {
          items[items.length - 1]!.text += ` ${l.trim()}`;
        } else break;
        i++;
      }
      blocks.push({ kind: "list", ordered, start: numbered ? Number(numbered[2]) : 1, items });
      continue;
    }
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i]!.trim() &&
      !FENCE.test(lines[i]!) &&
      !HEADING.test(lines[i]!) &&
      !BULLET.test(lines[i]!) &&
      !NUMBERED.test(lines[i]!) &&
      !MATH_OPEN.test(lines[i]!) &&
      !lines[i]!.trimStart().startsWith(">")
    ) {
      para.push(lines[i++]!);
    }
    if (!para.length) para.push(lines[i++]!);
    blocks.push({ kind: "p", lines: para });
  }
  return blocks;
}
