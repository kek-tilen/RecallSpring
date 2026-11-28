import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextDays } from "./format";
import { ReviewPage } from "./pages/Review";
import type { ReviewItem } from "./types";

// Next 14 days (2026-11-28): grouped by day in folds, a course filter, and a tip per bar with how many by course.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const days = nextDays(14);

function item(id: string, term: string, course: string, day: number): ReviewItem {
  return {
    concept_id: id,
    course_id: course,
    term,
    due_at: `${days[day]}T12:00:00Z`,
    is_due: day === 0,
    step: 1,
    evidence_count: 1,
    lapse_count: 0,
    last_review_at: null,
    due_reason: { message: `Reason for ${term}.` },
  } as unknown as ReviewItem;
}

const ITEMS = [
  item("c0", "Osmosis", "k1", 0),
  item("c1", "Diffusion", "k1", 1),
  item("c2", "Esters", "k2", 1),
  item("c3", "Endocytosis", "k1", 3),
];

function serve() {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
    if (path === "/reviews/due") return json({ items: ITEMS, note: "" });
    if (path === "/courses")
      return json([
        { id: "k1", title: "Cell Biology", color: "teal" },
        { id: "k2", title: "Organic Chemistry", color: "rose" },
      ]);
    if (path === "/answers/waiting") return json({ items: [], total: 0 });
    if (path === "/auth/session") return json({ user: { assistant: null } });
    if (path === "/settings/assistants") return json({ items: [], in_use: null, chosen: null });
    return json({ items: [] });
  });
}

function show() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ReviewPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const fold = (name: RegExp) => screen.getByText(name).closest("details") as HTMLDetailsElement;

describe("Next 14 days", () => {
  it("groups the coming reviews by day, with Tomorrow open and later days folded", async () => {
    serve();
    show();
    expect(await screen.findByText("Tomorrow")).toBeTruthy();
    expect(fold(/^Tomorrow$/).open).toBe(true);
    expect(within(fold(/^Tomorrow$/)).getByRole("link", { name: "Diffusion" })).toBeTruthy();
    expect(within(fold(/^Tomorrow$/)).getByText("Reason for Esters.")).toBeTruthy();
    expect(fold(/in 3 days/).open).toBe(false);
    // days without reviews get no fold
    expect(screen.queryByText(/in 2 days/)).toBeNull();
  });

  it("says per bar how many wait that day, by course, and a click opens that day", async () => {
    serve();
    show();
    const bars = within(await screen.findByRole("group", { name: "Reviews per day, the next 14 days" })).getAllByRole("button");
    expect(bars).toHaveLength(14);
    expect(bars[1]!.getAttribute("aria-label")).toMatch(/^Tomorrow, .+: 2 reviews \(Cell Biology 1, Organic Chemistry 1\)$/);
    expect(bars[2]!.getAttribute("aria-label")).toMatch(/: no reviews$/);
    fireEvent.mouseEnter(bars[3]!);
    expect(screen.getByRole("tooltip", { hidden: true }).textContent).toMatch(/: 1 review$/);
    fireEvent.mouseLeave(bars[3]!);
    // a click opens only that day and marks its bar until the day is closed
    fireEvent.click(bars[3]!);
    expect(fold(/in 3 days/).open).toBe(true);
    expect(fold(/^Tomorrow$/).open).toBe(false);
    expect(bars[3]!.getAttribute("aria-pressed")).toBe("true");
    expect(bars[3]!.className).toContain("picked");
    fireEvent.click(bars[1]!);
    expect(fold(/^Tomorrow$/).open).toBe(true);
    expect(fold(/in 3 days/).open).toBe(false);
    expect(bars[3]!.getAttribute("aria-pressed")).toBe("false");
  });

  it("shows the tip on a tap, for phones", async () => {
    serve();
    show();
    const bars = within(await screen.findByRole("group", { name: "Reviews per day, the next 14 days" })).getAllByRole("button");
    fireEvent.pointerDown(bars[1]!, { pointerType: "touch" });
    fireEvent.click(bars[1]!);
    expect(screen.getByRole("tooltip", { hidden: true }).textContent).toMatch(/^Tomorrow, .+: 2 reviews/);
  });

  it("filters the days and the bars by course, and remembers it", async () => {
    serve();
    show();
    fireEvent.change(await screen.findByRole("combobox", { name: "Show the next days for" }), { target: { value: "k2" } });
    expect(within(fold(/^Tomorrow$/)).getByRole("link", { name: "Esters" })).toBeTruthy();
    expect(within(fold(/^Tomorrow$/)).queryByRole("link", { name: "Diffusion" })).toBeNull();
    expect(screen.queryByText(/in 3 days/)).toBeNull();
    const bars = within(screen.getByRole("group", { name: "Reviews per day, the next 14 days" })).getAllByRole("button");
    expect(bars[1]!.getAttribute("aria-label")).toMatch(/: 1 review$/);
    expect(localStorage.getItem("rs-review-next-course")).toBe("k2");
  });
});
