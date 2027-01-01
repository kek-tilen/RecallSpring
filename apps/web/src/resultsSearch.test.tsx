import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ResultsPage } from "./pages/Results";
import { markParts, searchTerms } from "./search";
import type { QuizSummary } from "./types";

// Results search (2026-11-30): search and filters on the server, 10 simulations at a time grouped by month.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const quiz = (id: string, created_at: string, title = `Practice ${id}`): QuizSummary => ({
  id,
  course_id: "k1",
  title,
  mode: "practice",
  status: "submitted",
  items: 1,
  created_at,
  submitted_at: created_at,
  earned_points: 1,
  max_points: 2,
  pending_items: 0,
  version: 1,
  retake_of: null,
});

function Where() {
  const loc = useLocation();
  return <output data-testid="where">{loc.search + loc.hash}</output>;
}

function show(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/simulations"
            element={
              <>
                <ResultsPage />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("search terms and marks", () => {
  it("ignores case and accents, as the server does", () => {
    expect(searchTerms("  Rešitev   RFC ")).toEqual(["resitev", "rfc"]);
    const parts = markParts("Rešitev naloge po RFC 3227", searchTerms("resitev rfc"));
    expect(parts.filter((p) => p.mark).map((p) => p.text)).toEqual(["Rešitev", "RFC"]);
    expect(parts.map((p) => p.text).join("")).toBe("Rešitev naloge po RFC 3227");
    expect(markParts("nothing here", ["hash"])).toEqual([{ text: "nothing here", mark: false }]);
  });
});

describe("Results › Simulations search (2026-11-30)", () => {
  it("shows 10 by month with Show more, and searches with the words marked and the query in the address", async () => {
    const all = [
      ...Array.from({ length: 3 }, (_, i) => quiz(`d${i}`, `2026-12-0${i + 1}T08:00:00Z`)),
      ...Array.from({ length: 9 }, (_, i) => quiz(`n${i}`, `2026-11-${10 + i}T08:00:00Z`)),
    ].sort((a, b) => b.created_at.localeCompare(a.created_at));
    const asked: { url: URL; body: { query?: string; offset?: number } }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost");
      const body = JSON.parse((init?.body as string | undefined) ?? "{}") as { query?: string; offset?: number };
      asked.push({ url, body });
      const path = url.pathname.replace("/api/v1", "");
      if (path === "/results/simulations") {
        if (body.query) {
          const hit = quiz("rfc", "2026-11-30T08:00:00Z", "DF-2");
          return json({ items: [hit], matches: { rfc: "Which source on the RFC 3227 list comes first?" }, total: 1, offset: 0, limit: 10 });
        }
        const offset = body.offset ?? 0;
        return json({ items: all.slice(offset, offset + 10), matches: {}, total: all.length, offset, limit: 10 });
      }
      if (path.startsWith("/quizzes/")) return json({ quiz_id: "x", course_id: "k1", title: "x", status: "submitted", items: [], comparison: null });
      return json([]);
    });
    show("/simulations");
    const list = await screen.findByRole("list", { name: "Simulations" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(10);
    expect(list.textContent).toContain("December 2026");
    expect(list.textContent).toContain("November 2026");
    expect(screen.getByText("10 of 12")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show 2 more" }));
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Simulations" })).getAllByRole("listitem")).toHaveLength(12));
    expect(screen.queryByRole("button", { name: /more$/ })).toBeNull();
    expect(asked.some((a) => a.body.offset === 10)).toBe(true);

    fireEvent.change(screen.getByRole("searchbox", { name: "Search simulations" }), { target: { value: "rfc 3227" } });
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("#q=rfc+3227"), { timeout: 2000 });
    const found = await screen.findByText("1 of 1 match");
    expect(found).toBeTruthy();
    const row = within(screen.getByRole("list", { name: "Simulations" })).getAllByRole("listitem")[0]!;
    // (each row is there twice: a button beside the detail, a link on phones)
    expect([...within(row).getByRole("button").querySelectorAll("mark")].map((m) => m.textContent)).toEqual(["RFC", "3227"]);
    expect(row.textContent).toContain("“Which source on the RFC 3227 list comes first?”");

    fireEvent.change(screen.getByLabelText("Score"), { target: { value: "high" } });
    expect(screen.getByTestId("where").textContent).toBe("?score=high#q=rfc+3227");
    // the words never travel in an address, where server and proxy logs would keep them
    expect(asked.some((a) => a.body.query === "rfc 3227")).toBe(true);
    expect(asked.filter((a) => a.url.href.includes("3227"))).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getByTestId("where").textContent).toBe("");
    expect((screen.getByRole("searchbox", { name: "Search simulations" }) as HTMLInputElement).value).toBe("");
  });

  it("moves the words of an older address after #, and searches for them", async () => {
    const bodies: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input).endsWith("/results/simulations")) {
        bodies.push(String(init?.body));
        return json({ items: [], matches: {}, total: 0, offset: 0, limit: 10 });
      }
      return json([]);
    });
    show("/simulations?q=re%C5%A1itev+a%26b&kind=practice");
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("?kind=practice#q=re%C5%A1itev+a%26b"));
    expect((screen.getByRole("searchbox", { name: "Search simulations" }) as HTMLInputElement).value).toBe("rešitev a&b");
    await waitFor(() => expect(bodies.some((b) => JSON.parse(b).query === "rešitev a&b" && JSON.parse(b).kind === "practice")).toBe(true));
  });

  it("says when nothing matches and clears the search from there", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost");
      if (url.pathname.endsWith("/results/simulations")) return json({ items: [], matches: {}, total: 0, offset: 0, limit: 10 });
      return json([]);
    });
    show("/simulations?kind=diagnostic");
    fireEvent.click(await screen.findByRole("button", { name: "Clear the search and filters" }));
    expect(screen.getByTestId("where").textContent).toBe("");
  });
});
