import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RecentChanges, WaitingForOk, countsText } from "./components/WaitingForOk";
import type { ChangeProposal } from "./types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const MOVE: ChangeProposal = {
  id: "p1",
  kind: "move_files",
  state: "waiting",
  title: "Move 4 files in Computer Networks",
  course_id: "k1",
  items: ["L07 Routing.pdf", "L08 OSPF.pdf", "L09 BGP.pdf", "L10 NAT.pdf"].map((label, i) => ({ id: `s${i}`, label })),
  params: { to: "Lectures / Week 3" },
  notes: [{ tone: "keep", text: "Can be undone here afterwards." }],
  confirm_label: "Move 4 files",
  danger: false,
  type_to_confirm: null,
  proposed_by: "Codex",
  created_at: "2026-12-06T10:42:00Z",
  expires_at: "2026-12-07T10:42:00Z",
  decided_at: null,
  changed: null,
  can_undo: false,
};

const DELETE: ChangeProposal = {
  ...MOVE,
  id: "p2",
  kind: "delete_course",
  title: "Delete the course Physics",
  items: [{ id: "k2", label: "Physics", counts: { materials: 3, concepts: 1, answers: 0 } }],
  params: {},
  notes: [{ tone: "danger", text: "It moves to Recently deleted and can be restored there for 30 days." }],
  confirm_label: "Delete Physics",
  danger: true,
  type_to_confirm: "Physics",
};

function mount(node: React.ReactNode, routes: Record<string, (init?: RequestInit) => unknown>, url = "/") {
  const calls: { url: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const u = String(input instanceof Request ? input.url : input);
    calls.push({ url: u, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const key = Object.keys(routes).find((k) => u.endsWith(k));
    return json(key ? routes[key]!(init) : {});
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

describe("Waiting for your OK (2026-12-06)", () => {
  it("shows what would change and does it only on the click", async () => {
    const calls = mount(<WaitingForOk />, {
      "/proposals": () => [MOVE],
      "/proposals/p1/confirm": () => ({ ...MOVE, state: "done", can_undo: true }),
    });
    expect(await screen.findByRole("heading", { name: "Move 4 files in Computer Networks" })).toBeTruthy();
    expect(screen.getByText("Waiting for your OK")).toBeTruthy();
    expect(screen.getByText(/L07 Routing.pdf/).textContent).toContain("→ Lectures / Week 3");
    expect(screen.getByText("… and 1 more")).toBeTruthy();
    expect(calls.every((c) => !c.url.includes("/confirm"))).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Move 4 files" }));
    expect(await screen.findByRole("button", { name: "Undo" })).toBeTruthy();
    expect(screen.getByText("Done")).toBeTruthy();
  });

  it("deleting a course needs its exact name and spells out the counts", async () => {
    const calls = mount(<WaitingForOk />, {
      "/proposals": () => [DELETE],
      "/proposals/p2/confirm": () => ({ ...DELETE, state: "done", can_undo: true }),
    });
    const button = await screen.findByRole("button", { name: "Delete Physics" });
    expect(screen.getByText(/3 materials, 1 concept/)).toBeTruthy();
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/to confirm/), { target: { value: "physics" } });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/to confirm/), { target: { value: "Physics" } });
    fireEvent.click(button);
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/proposals/p2/confirm"))).toBe(true));
    expect(calls.find((c) => c.url.endsWith("/confirm"))?.body).toEqual({ confirm_title: "Physics" });
  });

  it("says nothing was done when something changed in between", async () => {
    mount(<WaitingForOk />, {
      "/proposals": () => [MOVE],
      "/proposals/p1/confirm": () => ({ ...MOVE, state: "stale", changed: ["L08 OSPF.pdf"] }),
    });
    fireEvent.click(await screen.findByRole("button", { name: "Move 4 files" }));
    expect((await screen.findByRole("status")).textContent).toMatch(/L08 OSPF.pdf. Nothing was done/);
  });

  it("Not now declines it; nothing shows when nothing waits", async () => {
    const calls = mount(<WaitingForOk />, {
      "/proposals": () => [MOVE],
      "/proposals/p1/decline": () => ({ ...MOVE, state: "declined" }),
    });
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(await screen.findByText("Not done")).toBeTruthy();
    expect(calls.some((c) => c.url.endsWith("/proposals/p1/decline"))).toBe(true);
    cleanup();
    mount(<WaitingForOk />, { "/proposals": () => [] });
    await waitFor(() => expect(screen.queryByRole("region")).toBeNull());
  });

  it("History lists confirmed changes with Undo", async () => {
    const calls = mount(<RecentChanges />, {
      "/proposals/recent": () => [{ ...MOVE, state: "done", can_undo: true }],
      "/proposals/p1/undo": () => ({ ...MOVE, state: "undone" }),
    });
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await screen.findByText("Undone")).toBeTruthy();
    expect(calls.some((c) => c.url.endsWith("/proposals/p1/undo"))).toBe(true);
  });

  it("counts in words", () => {
    expect(countsText({ materials: 1, facts: 2, answers: 0 })).toBe("1 material, 2 facts");
  });
});
