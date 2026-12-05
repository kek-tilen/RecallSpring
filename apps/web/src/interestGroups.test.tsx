import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { CoursesPage } from "./pages/Courses";

beforeAll(() => {
  // jsdom has no <dialog> methods.
  Object.assign(HTMLDialogElement.prototype, {
    showModal(this: HTMLDialogElement) {
      this.setAttribute("open", "");
    },
    close(this: HTMLDialogElement) {
      this.removeAttribute("open");
    },
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
const PROGRESS = { concepts: 1, study: { not_studied: 1, studied: 0, known: 0 }, bands: {} };
const course = (id: string, title: string, groupId: string | null, kind = "course", due = 0) => ({
  id,
  title,
  kind,
  group_id: groupId,
  status: "active",
  description: null,
  color: null,
  group_path: [],
  active_target: null,
  last_target: null,
  progress: PROGRESS,
  sources: 0,
  notes: 0,
  simulations: 0,
  due_reviews: due,
});
const group = (id: string, kind: string, name: string, position = 0) => ({
  id,
  parent_id: null,
  kind,
  name,
  position,
  status: "active",
  starts_on: null,
  ends_on: null,
  archived_at: null,
  courses: 0,
});

function serve() {
  const calls: { method: string; path: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const req = typeof input === "string" ? null : (input as Request);
    const url = typeof input === "string" ? input : req!.url;
    const path = new URL(url, "http://localhost").pathname.replace("/api/v1", "");
    const method = (init?.method ?? req?.method ?? "GET").toUpperCase();
    if (method !== "GET") calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null });
    if (path === "/overview/courses")
      return json([
        course("k1", "Biology 101", "s1"),
        course("i1", "Rust", "g1", "interest", 3),
        course("i2", "Go", "g1", "interest", 2),
        course("i3", "Spanish", "g2", "interest"),
        course("i4", "Photography", null, "interest"),
      ]);
    if (path === "/groups")
      return json([group("s1", "semester", "5th semester"), group("g1", "interest", "Programming", 0), group("g2", "interest", "Languages", 1)]);
    if (path === "/library/archived") return json({ groups: [], courses: [], folders: [], sources: [] });
    if (path === "/courses/deleted") return json([]);
    if (path === "/sources" || path === "/notes") return json([]);
    if (path === "/settings/assistants") return json({ items: [], in_use: null, chosen: null });
    return json({});
  });
  return calls;
}

function show() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <CoursesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Interest groups (2026-12-04)", () => {
  it("lists interests in their groups, then the ones not in a group; a closed group says what is due", async () => {
    serve();
    show();
    const interests = await screen.findByRole("region", { name: "Interests" });
    const programming = within(interests).getByRole("region", { name: "Interest group Programming" });
    expect(within(programming).getByText("Rust")).toBeTruthy();
    expect(within(interests).getByRole("region", { name: "Interests not in a group" }).textContent).toContain("Photography");
    // Interest groups are not shown among the semesters.
    expect(screen.queryByRole("region", { name: /Interest group .* Programming/ })).toBeNull();
    expect(screen.getAllByText("Programming")).toHaveLength(1);

    const toggle = within(programming).getByRole("button", { name: /Programming/, expanded: true });
    fireEvent.click(toggle);
    expect(within(programming).queryByText("Rust")).toBeNull();
    expect(within(programming).getByText("2 interests · 5 due")).toBeTruthy();
  });

  it("moves a group down and deletes one after confirming", async () => {
    const calls = serve();
    show();
    const languages = await screen.findByRole("region", { name: "Interest group Languages" });
    const programming = screen.getByRole("region", { name: "Interest group Programming" });
    expect(within(languages).queryByRole("button", { name: "Move down" })).toBeNull();
    fireEvent.click(within(programming).getByRole("button", { name: "Move down" }));
    await vi.waitFor(() => expect(calls.filter((c) => c.method === "PATCH")).toHaveLength(2));
    expect(calls).toContainEqual({ method: "PATCH", path: "/groups/g2", body: { position: 0 } });
    expect(calls).toContainEqual({ method: "PATCH", path: "/groups/g1", body: { position: 1 } });

    fireEvent.click(within(languages).getByRole("button", { name: "Delete group…" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete the group Languages?" });
    expect(dialog.textContent).toContain("they move to Not in a group");
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete group" }));
    await vi.waitFor(() => expect(calls).toContainEqual({ method: "DELETE", path: "/groups/g2", body: null }));
  });
});
