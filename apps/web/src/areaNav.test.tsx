import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CoursesAreaNav } from "./components/AreaNav";

// Courses, Library and Notes as one area with pills on all three pages (2026-12-06).

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function json(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

function show(path: string) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const p = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
    if (p === "/sources") return json([{ id: "s1" }, { id: "s2" }, { id: "s3" }]);
    if (p === "/notes") return json([{ id: "n1" }]);
    return new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404 });
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <CoursesAreaNav />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Courses area pills", () => {
  it("marks the page you are on and shows what Library and Notes hold", async () => {
    show("/library");
    const nav = screen.getByRole("navigation", { name: "Courses area" });
    expect(screen.getByRole("link", { name: /^Library/ }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: "Courses" }).getAttribute("aria-current")).toBeNull();
    expect(await screen.findByText("3 files")).toBeTruthy();
    expect(await screen.findByText("1")).toBeTruthy();
    expect(nav.querySelectorAll("a")).toHaveLength(3);
  });

  it("moves between the pills with the arrow keys", () => {
    show("/courses");
    const courses = screen.getByRole("link", { name: "Courses" });
    courses.focus();
    fireEvent.keyDown(courses, { key: "ArrowRight" });
    expect(document.activeElement?.textContent).toMatch(/^Library/);
    fireEvent.keyDown(document.activeElement as Element, { key: "ArrowLeft" });
    fireEvent.keyDown(document.activeElement as Element, { key: "ArrowLeft" });
    expect(document.activeElement?.textContent).toMatch(/^Notes/);
  });
});
