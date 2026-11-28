/**
 * Fitting a cheat sheet on paper (2026-11-28). The printed sheet is A4 in `columns` columns. With a length limit
 * the text gets smaller first (9 pt down to 7 pt in half points); if it still does not fit, the strongest concepts
 * are left out (drop_rank 0 first), never a concept with a pinned line. Everything is measured on the page itself:
 * the print copy is laid out off screen as one column at the real column width, so its height divided by the
 * room on the pages says whether it fits.
 */
import type { CheatSheetOptions } from "./types";

export const PAGE_MM = { width: 210, height: 297, top: 12, side: 10, bottom: 10 } as const;
export const GAP_MM = 4;
export const FONT_MAX = 9;
export const FONT_MIN = 7;
export const FONT_STEP = 0.5;
/** CSS pixels are fixed at 96 per inch. */
export const PX_PER_MM = 96 / 25.4;
/** Columns and pages break between concepts, so some room at the bottom of each column stays empty. */
const USABLE = 0.92;

/** Pages the sheet may use, or null for no limit. A sheet is one side of A4 unless both sides may be used. */
export function pageLimit(o: CheatSheetOptions): number | null {
  if (o.length === "none") return null;
  const sheets = o.length === "one" ? 1 : o.max_sheets;
  return sheets * (o.both_sides ? 2 : 1);
}

export function columnWidthMm(columns: number): number {
  const inner = PAGE_MM.width - 2 * PAGE_MM.side;
  return (inner - GAP_MM * (columns - 1)) / columns;
}

/** Room for the text, in millimetres of one column laid end to end. */
export function capacityMm(o: CheatSheetOptions): number | null {
  const pages = pageLimit(o);
  if (pages === null) return null;
  const column = PAGE_MM.height - PAGE_MM.top - PAGE_MM.bottom;
  return pages * o.columns * column * USABLE;
}

export interface DropCandidate {
  id: string;
  dropRank: number;
  pinned: boolean;
  heightMm: number;
}

/**
 * The concepts to leave out so `excessMm` fits: the strongest first, skipping pinned ones. `overflow` is true when
 * even leaving out everything allowed is not enough (the pinned lines alone are too long).
 */
export function planDrops(candidates: DropCandidate[], excessMm: number): { dropped: string[]; overflow: boolean } {
  const dropped: string[] = [];
  let saved = 0;
  for (const c of [...candidates].sort((a, b) => a.dropRank - b.dropRank)) {
    if (saved >= excessMm) break;
    if (c.pinned || c.heightMm <= 0) continue;
    dropped.push(c.id);
    saved += c.heightMm;
  }
  return { dropped, overflow: saved < excessMm };
}

/** A CSS string literal for an @page margin box (the course and exam names); quotes, backslashes and line breaks escaped. */
export function cssString(text: string): string {
  return `"${text.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/[\r\n\f]+/g, " ").replace(/</g, "\\3c ")}"`;
}

/** A4 with the header line (course, exam, date) top left and the page numbers top right; no logo. */
export function pageCss(header: string): string {
  const box = "font: 7pt system-ui, sans-serif; color: #555;";
  return (
    `@page { size: A4; margin: ${PAGE_MM.top}mm ${PAGE_MM.side}mm ${PAGE_MM.bottom}mm; ` +
    `@top-left { content: ${cssString(header)}; ${box} } ` +
    `@top-right { content: counter(page) " / " counter(pages); ${box} } }`
  );
}
