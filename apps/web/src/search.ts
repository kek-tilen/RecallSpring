// Results search (2026-11-30): the server matches without case and accents; the same folding marks the matches.

/** Lower case without accents ("Rešitev" → "resitev"), with the index in the original text of each folded char. */
function foldWithMap(text: string): { folded: string; at: number[] } {
  let folded = "";
  const at: number[] = [];
  for (let i = 0; i < text.length; ) {
    const ch = String.fromCodePoint(text.codePointAt(i)!);
    for (const c of ch.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase()) {
      folded += c;
      at.push(i);
    }
    i += ch.length;
  }
  return { folded, at };
}

export function fold(text: string): string {
  return foldWithMap(text).folded;
}

/** The words of a query, folded; every word must appear in a match. */
export function searchTerms(query: string | null | undefined): string[] {
  return fold(query ?? "")
    .split(/\s+/)
    .filter(Boolean);
}

/** Parts of the text, each marked or not, for showing the matches of the query's words. */
export function markParts(text: string, terms: string[]): { text: string; mark: boolean }[] {
  if (terms.length === 0 || !text) return [{ text, mark: false }];
  const { folded, at } = foldWithMap(text);
  const ranges: [number, number][] = [];
  for (const term of terms) {
    for (let from = folded.indexOf(term); from >= 0; from = folded.indexOf(term, from + term.length)) {
      const end = from + term.length;
      ranges.push([at[from]!, end < at.length ? at[end]! : text.length]);
    }
  }
  if (ranges.length === 0) return [{ text, mark: false }];
  ranges.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const r of ranges) {
    const last = merged.at(-1);
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push([...r]);
  }
  const parts: { text: string; mark: boolean }[] = [];
  let pos = 0;
  for (const [a, b] of merged) {
    if (a > pos) parts.push({ text: text.slice(pos, a), mark: false });
    parts.push({ text: text.slice(a, b), mark: true });
    pos = b;
  }
  if (pos < text.length) parts.push({ text: text.slice(pos), mark: false });
  return parts;
}
