import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { SettingsPage } from "./pages/Settings";

/** Delete now, Your space and Delete my account (ADR-016 §2 and §3, 2026-12-07). */

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const DAY = 86_400_000;
const MB = 1024 * 1024;
const iso = (ms: number) => new Date(ms).toISOString();

function list(now: number) {
  return {
    restorable_days: 30,
    bytes: 186 * MB,
    backup_days: 35,
    items: [
      {
        type: "file",
        id: "s1",
        title: "Lecture 7 · Membranes.mp3",
        course_title: "Cell Biology",
        deleted_at: iso(now),
        restorable_until: iso(now + 30 * DAY),
        file_kind: "audio",
        bytes: 142 * MB,
      },
      {
        type: "course",
        id: "c1",
        title: "Organic Chemistry",
        course_title: null,
        deleted_at: iso(now - 25 * DAY),
        restorable_until: iso(now + 5 * DAY - 60_000),
        brings: { notes: 12, exams: 1, materials: 9 },
        bytes: 44 * MB,
      },
    ],
  };
}

const space = {
  allowance_bytes: 200 * MB,
  used_bytes: 164 * MB,
  kinds: { library: 76 * MB, deleted: 44 * MB, imports: 24 * MB, exports: 12 * MB, derived: 8 * MB },
};

function setup(hash: string, operator = false) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url.endsWith("/deleted/purge")) return json({ items: 1, rows: 4, freed_bytes: 142 * MB, deleted: { ...list(Date.now()), items: [] } });
    if (url.includes("/deleted")) return json(list(Date.now()));
    if (url.includes("/settings/space")) return json(space);
    if (url.includes("/auth/session"))
      return json({ user: { id: "u1", username: "ana.b", timezone: "Europe/Ljubljana", assistant: null, operator }, expires_at: "2027-01-01T00:00:00Z" });
    if (url.includes("/auth/passkeys")) return json({ remote_host: null, password_changed_at: iso(0), password_changed: true, passkeys: [], confirmed_until: null });
    if (url.endsWith("/auth/confirm")) return json({ remote_host: null, password_changed_at: iso(0), password_changed: true, passkeys: [], confirmed_until: iso(Date.now() + 300_000) });
    if (url.endsWith("/settings/account/delete")) return new Response(null, { status: 204 });
    return json({ code: "not_found", message: "Not found." }, 404);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/settings${hash}`]}>
        <Routes>
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/login" element={<p>The sign-in page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

describe("Delete now", () => {
  it("lists files with their size and removes one for good once delete is typed", async () => {
    const calls = setup("#data");
    expect(await screen.findByText(/2 items · 186 MB · restorable for 30 days · the next one goes in 4 days/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Open recently deleted" }));
    const rows = within(screen.getByRole("list", { name: "Recently deleted items" })).getAllByRole("listitem");
    expect(within(rows[0]!).getByText("File")).toBeTruthy();
    expect(rows[0]!.textContent).toContain("142 MB");

    fireEvent.click(screen.getByRole("button", { name: "Delete file Lecture 7 · Membranes.mp3 now" }));
    const dialog = screen.getByRole("dialog", { name: "Delete “Lecture 7 · Membranes.mp3” now?" });
    expect(within(dialog).getByText(/the file \(142 MB\) and its transcript/)).toBeTruthy();
    expect(within(dialog).getByText("You cannot undo this yourself.")).toBeTruthy();
    expect(within(dialog).getByText("Backups keep a copy, normally for up to 35 days; the operator can restore from them only if you ask.")).toBeTruthy();
    const confirm = within(dialog).getByRole("button", { name: "Delete for good" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText("Type delete to confirm"), { target: { value: "dele" } });
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText("Type delete to confirm"), { target: { value: " DELETE " } });
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);

    expect((await screen.findByText(/Done: 1 item deleted for good, 142 MB freed/)).getAttribute("role")).toBe("status");
    const purge = calls.find((c) => c.url.endsWith("/deleted/purge"));
    expect(purge?.body).toEqual({ confirm: "DELETE", items: [{ type: "file", id: "s1" }] });
  });

  it("says what a course takes with it, and Delete all names the total", async () => {
    const calls = setup("#data");
    fireEvent.click(await screen.findByRole("button", { name: "Open recently deleted" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete course Organic Chemistry now" }));
    const dialog = screen.getByRole("dialog", { name: "Delete “Organic Chemistry” now?" });
    expect(within(dialog).getByText("the course with its 12 notes, 1 exam and 9 files (44 MB)")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    fireEvent.click(screen.getByRole("button", { name: "Delete all now…" }));
    const all = screen.getByRole("dialog", { name: "Delete all 2 items now?" });
    expect(within(all).getByText(/186 MB is freed/)).toBeTruthy();
    fireEvent.change(within(all).getByLabelText("Type delete to confirm"), { target: { value: "delete" } });
    fireEvent.click(within(all).getByRole("button", { name: "Delete for good" }));
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/deleted/purge"))?.body).toEqual({ confirm: "delete", all: true }));
  });
});

describe("Your space", () => {
  it("is the first row of Data & backups, with a meter and what takes the space", async () => {
    setup("#data");
    expect(await screen.findByText("164 MB of 200 MB")).toBeTruthy();
    const titles = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(titles[0]).toBe("Your space");
    const meter = screen.getByRole("meter", { name: "Your space" });
    expect(meter.getAttribute("aria-valuetext")).toBe("164 MB of 200 MB");
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    const legend = screen.getByRole("list", { name: "What takes your space" });
    expect(legend.textContent).toContain("Recently deleted: 44 MB");
    expect(legend.textContent).toContain("Pages, waveforms, transcription: 8 MB");
  });
});

describe("Delete my account", () => {
  it("asks for the sign-in name and the password, then signs out", async () => {
    const calls = setup("#account");
    fireEvent.click(await screen.findByRole("button", { name: "Delete my account…" }));
    const dialog = screen.getByRole("dialog", { name: "Delete your account?" });
    expect(within(dialog).getByRole("link", { name: "Export my data" }).getAttribute("href")).toBe("/settings#export");
    const submit = within(dialog).getByRole("button", { name: "Delete my account" }) as HTMLButtonElement;
    fireEvent.change(within(dialog).getByLabelText(/Type your sign-in name/), { target: { value: "ana" } });
    fireEvent.change(within(dialog).getByLabelText("Password"), { target: { value: "secret words" } });
    expect(submit.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText(/Type your sign-in name/), { target: { value: "Ana.B" } });
    expect(submit.disabled).toBe(false);
    const replace = vi.fn();
    vi.spyOn(window, "location", "get").mockReturnValue({ ...window.location, replace } as Location);
    fireEvent.click(submit);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login?account=deleted"));
    const order = calls.filter((c) => c.method === "POST").map((c) => c.url.replace(/^.*\/api\/v1/, ""));
    expect(order).toEqual(["/auth/confirm", "/settings/account/delete"]);
    expect(calls.find((c) => c.url.endsWith("/settings/account/delete"))?.body).toEqual({ username: "Ana.B" });
  });

  it("is not offered to the operator", async () => {
    setup("#account", true);
    expect(await screen.findByText(/The operator's account runs this server/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Delete my account…" })).toBeNull();
  });
});
