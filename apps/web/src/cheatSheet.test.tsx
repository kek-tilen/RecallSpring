import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { capacityMm, columnWidthMm, cssString, pageCss, pageLimit, planDrops } from "./cheatSheetFit";
import { CheatSheetPage } from "./pages/CheatSheet";
import type { CheatSheet, CheatSheetItem, CheatSheetOptions } from "./types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const OPTIONS: CheatSheetOptions = {
  length: "none",
  max_sheets: 2,
  both_sides: false,
  columns: 2,
  include: { key_points: true, notes: true, mistakes: false, review_first: false, refs: true },
};

const item = (id: string, over: Partial<CheatSheetItem> = {}): CheatSheetItem => ({
  id,
  concept_id: "c1",
  kind: "point",
  text: `Line ${id}`,
  original_text: null,
  formula: null,
  refs: [{ section_id: "s1", source_id: "src1", filename: "L1.pdf", page: 6, label: "L1 p. 6" }],
  note: null,
  pinned: false,
  hidden: false,
  edited: false,
  carried_over: false,
  provider: "claude",
  model: null,
  updated_at: "2026-11-28T18:40:00Z",
  ...over,
});

const SHEET: CheatSheet = {
  id: "sh1",
  revision: 3,
  updated_at: "2026-11-28T18:40:00Z",
  target: {
    id: "t1",
    name: "Midterm",
    kind: "kolokvij",
    status: "active",
    due_date: "2026-12-08",
    days_left: 10,
    scope_description: "",
    course: { id: "k1", title: "Cell Biology", color: null },
  },
  options: OPTIONS,
  groups: [
    {
      title: "Membranes",
      pages: "pp. 1-12",
      concepts: [
        {
          id: "c1",
          term: "Passive transport",
          state: "developing",
          drop_rank: 1,
          items: [
            item("i1"),
            item("i2", { kind: "formula", text: "Nernst", formula: "E = \\frac{RT}{zF}" }),
            item("i3", { kind: "note", text: "three out, two in", refs: [], note: { id: "n1", title: "Pump", saved_at: "2026-11-19T10:00:00Z", deleted: false, changed_since: false } }),
            item("i4", { text: "Hidden line", hidden: true }),
          ],
        },
        { id: "c2", term: "Osmosis", state: "not_studied", drop_rank: 2, items: [] },
      ],
    },
  ],
  mistakes: [
    { concept_id: "c1", term: "Passive transport", attempt_id: "a1", grade: 2, gaps: ["net movement goes outward"], answered_at: "2026-11-28T09:00:00Z", question: "Why?" },
  ],
  review_first: [{ concept_id: "c1", term: "Passive transport", reason: "Last answer Partial" }],
  counts: { concepts: 2, points: 2, notes: 1, hidden: 1, mistakes: 1, without_lines: 1 },
  prompt: "Make my cheat sheet for Cell Biology: Midterm.",
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/exams/t1/cheat-sheet"]}>
        <Routes>
          <Route path="/exams/:targetId/cheat-sheet" element={<CheatSheetPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const printed = () => screen.getByTestId("cheat-print");

describe("Cheat sheet page (2026-11-28)", () => {
  it("shows lines by material, with their sources, and prints only visible lines", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => json(SHEET));
    renderPage();
    await screen.findByRole("heading", { name: "Lines" });
    expect(screen.getAllByText("Line i1")).toHaveLength(2); // on screen and in the print copy
    expect(screen.getByText("No lines yet: Osmosis")).toBeTruthy();
    expect(screen.getByRole("link", { name: /from your note/ }).getAttribute("href")).toBe("/notes/n1");
    expect(screen.getByRole("link", { name: "Export Markdown" }).getAttribute("href")).toBe("/api/v1/targets/t1/cheat-sheet.md");
    const sheet = printed();
    expect(sheet.textContent).toContain("Line i1");
    expect(sheet.textContent).toContain("L1 p. 6");
    expect(sheet.textContent).not.toContain("Hidden line");
    // optional parts are off by default: no mistakes, no review first, and no logo or watermark
    expect(sheet.textContent).not.toContain("Mistake");
    expect(sheet.textContent).not.toContain("Review first");
    expect(sheet.textContent).not.toContain("RecallSpring");
    expect(screen.queryByRole("heading", { name: "Your mistakes" })).toBeNull();
    expect(sheet.getAttribute("data-header")).toBe("Cell Biology · Midterm · 8 Dec 2026");
  });

  it("pins a line through the API and saves options as they change", async () => {
    const calls: { method: string; url: string; body: unknown }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (method === "PATCH") return json({ ...item("i1"), pinned: true, removed: false });
      if (method === "PUT") return json({ options: JSON.parse(String(init?.body)), revision: 4 });
      return json(SHEET);
    });
    renderPage();
    await screen.findByRole("heading", { name: "Lines" });
    const group = screen.getByRole("group", { name: /Key point: Line i1/ });
    fireEvent.click(within(group).getByRole("button", { name: "Pin" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    const patch = calls.find((c) => c.method === "PATCH")!;
    expect(patch.url).toBe("/api/v1/cheat-sheet-items/i1");
    expect(patch.body).toEqual({ pinned: true });

    fireEvent.click(screen.getByRole("button", { name: "One sheet" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: /Your mistakes/ }));
    await waitFor(() => expect(calls.filter((c) => c.method === "PUT")).toHaveLength(2));
    const last = calls.filter((c) => c.method === "PUT").at(-1)!;
    expect(last.url).toBe("/api/v1/targets/t1/cheat-sheet/options");
    expect(last.body).toMatchObject({ length: "one", include: { mistakes: true } });
    await waitFor(() => expect(printed().textContent).toContain("net movement goes outward"));
    expect(screen.getByRole("heading", { name: "Your mistakes" })).toBeTruthy();
  });

  it("asks for the assistant when nothing is written yet", async () => {
    const group = SHEET.groups[0]!;
    const empty = { ...SHEET, groups: [{ ...group, concepts: group.concepts.slice(1) }], counts: { ...SHEET.counts, points: 0, notes: 0, hidden: 0 } };
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => json(empty));
    renderPage();
    expect(await screen.findByRole("heading", { name: "Ask your assistant to fill this part" })).toBeTruthy();
    expect(screen.getByText(/Make my cheat sheet for Cell Biology: Midterm\./)).toBeTruthy();
  });
});

describe("Fitting the sheet", () => {
  it("counts pages from the length options", () => {
    expect(pageLimit(OPTIONS)).toBeNull();
    expect(capacityMm(OPTIONS)).toBeNull();
    expect(pageLimit({ ...OPTIONS, length: "one" })).toBe(1);
    expect(pageLimit({ ...OPTIONS, length: "one", both_sides: true })).toBe(2);
    expect(pageLimit({ ...OPTIONS, length: "max", max_sheets: 3, both_sides: true })).toBe(6);
    expect(capacityMm({ ...OPTIONS, length: "one", columns: 2 })).toBeCloseTo(2 * (capacityMm({ ...OPTIONS, length: "one", columns: 1 }) ?? 0));
    expect(columnWidthMm(1)).toBe(190);
    expect(columnWidthMm(2)).toBe(93);
  });

  it("leaves out the strongest concepts first and never a pinned one", () => {
    const c = [
      { id: "weak", dropRank: 3, pinned: false, heightMm: 20 },
      { id: "solid-pinned", dropRank: 0, pinned: true, heightMm: 50 },
      { id: "solid", dropRank: 1, pinned: false, heightMm: 10 },
      { id: "developing", dropRank: 2, pinned: false, heightMm: 10 },
    ];
    expect(planDrops(c, 15)).toEqual({ dropped: ["solid", "developing"], overflow: false });
    expect(planDrops(c, 100)).toEqual({ dropped: ["solid", "developing", "weak"], overflow: true });
    expect(planDrops(c, 0)).toEqual({ dropped: [], overflow: false });
  });

  it("prints A4 with one header line and page numbers", () => {
    const css = pageCss('Bio "1"');
    expect(css).toContain("size: A4");
    expect(css).toContain('@top-left { content: "Bio \\"1\\""');
    expect(css).toContain("counter(page)");
  });

  it("escapes names for the page header", () => {
    expect(cssString('A "b" \\ c\nd')).toBe('"A \\"b\\" \\\\ c d"');
    expect(cssString("</style>")).not.toContain("<");
  });
});
