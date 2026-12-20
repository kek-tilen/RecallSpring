import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ExportRow } from "./components/ExportRow";
import type { ExportItem, ExportView } from "./types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const courses = [
  { id: "c1", title: "Biology", files: 10, bytes: 300 * 1024 ** 2, notes: 4, answers: 20 },
  { id: "c2", title: "History", files: 2, bytes: 5 * 1024 ** 2, notes: 1, answers: 0 },
];

const item = (over: Partial<ExportItem>): ExportItem => ({
  id: "e1",
  state: "queued",
  destination: "download",
  options: { course_ids: null, material: true, notes: true, answers: true },
  progress: null,
  counts: null,
  byte_size: null,
  file_name: "RecallSpring export 2026-11-27.zip",
  error: null,
  created_at: "2026-11-27T09:00:00+00:00",
  finished_at: null,
  expires_at: null,
  downloaded_at: null,
  ...over,
});

const view = (current: ExportItem | null, last: string | null = null, over: Partial<ExportView> = {}): ExportView => ({
  courses,
  chats: 7,
  recently_deleted: { items: 3, bytes: 20 * 1024 ** 2 },
  current,
  last_export_at: last,
  keep_hours: 24,
  ...over,
});

const signIn = (confirmed: boolean) => ({
  passkeys: [],
  confirmed_until: confirmed ? new Date(Date.now() + 290_000).toISOString() : null,
});

function serve(first: ExportView, routes: Record<string, (body: unknown) => unknown> = {}, confirmed = true) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, url, body });
    const hit = Object.entries(routes).find(([p]) => method === "POST" && url.endsWith(p));
    const out = hit ? hit[1](body) : url.endsWith("/auth/passkeys") ? signIn(confirmed) : first;
    const status = (out as { code?: string }).code ? 403 : 200;
    return new Response(JSON.stringify(out), { status, headers: { "Content-Type": "application/json" } });
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ExportRow />
    </QueryClientProvider>,
  );
  return calls;
}

const posted = (calls: { method: string; url: string; body: unknown }[], path = "/exports") =>
  calls.filter((c) => c.method === "POST" && c.url.endsWith(path));
const make = () => waitFor(() => expect((screen.getByRole("button", { name: "Make the export" }) as HTMLButtonElement).disabled).toBe(false));

describe("Export row", () => {
  it("exports everything with one button", async () => {
    const calls = serve(view(null), {
      "/exports": () => view(item({ state: "running", progress: { done_files: 3, total_files: 12 } })),
      "/exports/e1/cancel": () => view(item({ state: "cancelled" })),
    });
    expect(await screen.findByText("Never · everything of yours as a ZIP of plain files")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    expect((screen.getByLabelText("Everything") as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText("About 305 MB · 12 files, 5 notes, 20 answers, 7 chats")).toBeTruthy();
    expect((screen.getByLabelText(/Recently deleted \(3 items, 20 MB\)/) as HTMLInputElement).checked).toBe(false);
    await make();
    fireEvent.click(screen.getByRole("button", { name: "Make the export" }));
    await waitFor(() =>
      expect(posted(calls)[0]?.body).toEqual({
        course_ids: null,
        material: true,
        notes: true,
        answers: true,
        chats: true,
        activity: true,
        account: true,
        deleted: false,
        destination: "download",
      }),
    );
    expect(await screen.findByText("3 of 12 steps")).toBeTruthy();
    expect(screen.getByText(/Today says when it is ready/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(posted(calls, "/exports/e1/cancel")).toHaveLength(1));
  });

  it("chooses courses and parts; the account and Recently deleted go only with everything", async () => {
    const calls = serve(view(null), { "/exports": () => view(item({})) });
    fireEvent.click(await screen.findByRole("button", { name: "Export" }));
    fireEvent.click(screen.getByLabelText(/Recently deleted/));
    expect(screen.getByText(/About 325 MB/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Choose…"));
    expect(screen.getByLabelText(/^Account/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Only some"));
    expect(screen.queryByLabelText(/^Account/)).toBeNull();
    expect(screen.queryByLabelText(/Recently deleted/)).toBeNull();
    fireEvent.click(screen.getByLabelText("History"));
    fireEvent.click(screen.getByLabelText(/Answers, grades/));
    expect(screen.getByText("About 300 MB · 10 files, 4 notes")).toBeTruthy();
    await make();
    fireEvent.click(screen.getByRole("button", { name: "Make the export" }));
    await waitFor(() =>
      expect(posted(calls)[0]?.body).toEqual({
        course_ids: ["c1"],
        material: true,
        notes: true,
        answers: false,
        chats: true,
        activity: true,
        account: false,
        deleted: false,
        destination: "download",
      }),
    );
  });

  it("asks to confirm it is you first, then goes on by itself", async () => {
    const calls = serve(view(null), { "/auth/confirm": () => signIn(true), "/exports": () => view(item({})) }, false);
    fireEvent.click(await screen.findByRole("button", { name: "Export" }));
    await make();
    fireEvent.click(screen.getByRole("button", { name: "Make the export" }));
    expect(await screen.findByText(/Before a copy of your data is made/)).toBeTruthy();
    expect(posted(calls)).toHaveLength(0);
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "synthetic password" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(posted(calls)).toHaveLength(1));
  });

  it("asks again when the server says the confirmation ran out", async () => {
    let asked = 0;
    const refuse = () => (asked++ ? view(item({})) : { code: "confirm_required", message: "Confirm it is you first." });
    const calls = serve(view(null), { "/auth/confirm": () => signIn(true), "/exports": refuse });
    fireEvent.click(await screen.findByRole("button", { name: "Export" }));
    await make();
    fireEvent.click(screen.getByRole("button", { name: "Make the export" }));
    expect(await screen.findByText(/Before a copy of your data is made/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "synthetic password" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(posted(calls)).toHaveLength(2));
  });

  it("offers the finished ZIP and says it is kept a day, unencrypted", async () => {
    const expires = new Date(Date.now() + 20 * 3600_000).toISOString();
    const counts = { files: 214, notes: 63, answers: 412, chats: 5, simulations: 0, missing_files: 1 };
    const ready = item({ state: "ready", byte_size: 1.2 * 1024 ** 3, counts, expires_at: expires });
    const calls = serve(view(ready), { "/exports/e1/cancel": () => view(item({ state: "expired" }), "2026-11-27T09:05:00+00:00") });
    expect(await screen.findByText(/Ready · 1.2 GB · kept until/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    expect(screen.getByRole("link", { name: "Download" }).getAttribute("href")).toBe("/api/v1/exports/e1/download");
    expect(screen.getByText("214 files, 63 notes, 412 answers, 5 chats")).toBeTruthy();
    expect(screen.getByText(/1 file could not be found on the server and is not in it/)).toBeTruthy();
    expect(screen.getByText(/Kept here for 24 hours, then deleted. It is not encrypted/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Make a new one" }));
    expect(screen.getByRole("button", { name: "Make the export" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete it now" }));
    await waitFor(() => expect(posted(calls, "/exports/e1/cancel")).toHaveLength(1));
    expect(await screen.findByText(/last export 27 Nov 2026/)).toBeTruthy();
  });

  it("downloads only after confirming it is you", async () => {
    const ready = item({ state: "ready", byte_size: 1024, expires_at: new Date(Date.now() + 3600_000).toISOString() });
    serve(view(ready), { "/auth/confirm": () => signIn(true) }, false);
    fireEvent.click(await screen.findByRole("button", { name: "Download" }));
    const link = screen.getByRole("link", { name: "Download" });
    const went: boolean[] = [];
    // React's own listener is on the root, below the document: this one sees what it decided, then keeps jsdom still.
    const watch = (e: MouseEvent) => {
      if (e.target !== link) return;
      went.push(!e.defaultPrevented);
      e.preventDefault();
    };
    document.addEventListener("click", watch);
    fireEvent.click(link);
    expect(await screen.findByText(/Before the copy of your data is downloaded/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "synthetic password" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(went).toEqual([false, true]));
    document.removeEventListener("click", watch);
  });

  it("is there without a course too", async () => {
    serve(view(null, null, { courses: [], chats: 0, recently_deleted: { items: 0, bytes: 0 } }));
    fireEvent.click(await screen.findByRole("button", { name: "Export" }));
    await make();
    expect(screen.queryByLabelText(/Recently deleted/)).toBeNull();
  });

  it("says when the last export failed", async () => {
    serve(view(item({ state: "failed", error: "not_enough_space", finished_at: "2026-11-27T09:00:00+00:00" })));
    expect(await screen.findByText(/The last export failed · The server ran out of disk space/)).toBeTruthy();
  });
});
