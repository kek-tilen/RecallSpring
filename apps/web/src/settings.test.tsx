import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SECTIONS, SettingsPage } from "./pages/Settings";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function show(entry: string) {
  vi.spyOn(globalThis, "fetch").mockImplementation(
    async () => new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404, headers: { "Content-Type": "application/json" } }),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}>
        <SettingsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const where = (title: string) => screen.getByRole("heading", { level: 3, name: title }).closest(".settings-section")?.id;

describe("Settings", () => {
  it("lists five sections on the left (Server only for the operator) and shows one at a time", () => {
    show("/settings");
    const toc = screen.getByRole("navigation", { name: "Settings sections" });
    expect(within(toc).getByRole("heading", { level: 1, name: "Settings" })).toBeTruthy();
    const links = within(toc).getAllByRole("link", { name: /^(?!\?$)/ });
    const sections = links.filter((a) => a.getAttribute("href")?.includes("#"));
    expect(sections.map((a) => a.textContent)).toEqual(["Study", "Assistants", "Data & backups", "Appearance", "Account & system"]);
    expect(sections.map((a) => a.getAttribute("href"))).toEqual(SECTIONS.filter((s) => s.id !== "server").map((s) => `/settings#${s.id}`));
    expect(sections[0]!.getAttribute("aria-current")).toBe("page");
    expect(sections[1]!.getAttribute("aria-current")).toBeNull();
    // only Study is shown
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(["Study"]);
    expect(where("Study time")).toBe("study");
    expect(screen.queryByRole("heading", { level: 3, name: "Theme" })).toBeNull();
  });

  it("opens the section that holds a card an old link names", () => {
    show("/settings#chatgpt");
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(["Assistants"]);
    expect(document.getElementById("connector")?.closest(".settings-section")?.id).toBe("assistants");
    cleanup();
    show("/settings#service");
    expect(where("Profile")).toBe("account");
    expect(document.getElementById("service")).toBeNull(); // only the operator sees how the server runs (2026-12-21)
    cleanup();
    show("/settings#recently-deleted");
    expect(where("Recently deleted")).toBe("data");
    cleanup();
    show("/settings#offsite-copy");
    expect(where("Backups")).toBe("data");
  });

  it("keeps Backups, History and Recently deleted under Data & backups", () => {
    show("/settings#data");
    expect(where("Backups")).toBe("data");
    expect(where("History")).toBe("data");
    expect(where("Recently deleted")).toBe("data");
    expect(screen.getByRole("link", { name: "Open history" }).getAttribute("href")).toBe("/history");
    expect(document.getElementById("backups")).toBeTruthy();
  });

  it("chooses where backups go after checking the folder", async () => {
    const status = {
      enabled: true,
      location: "C:\RS\local-data\backups",
      location_source: "default",
      server_location: "C:\RS\local-data\backups",
      folder_from_web: true,
      sync: null,
      can_change: true,
      same_disk_as_storage: true,
      schedule: { every: "days", days: 1, day_of_month: null, at: "03:00", source: "server" },
      schedule_label: "Daily at 03:00",
      timezone: "Europe/Ljubljana",
      keep_last: 7,
      keeps: "daily_weekly",
      keep_daily: 7,
      keep_weekly: 4,
      last_attempt_at: null,
      last_success_at: null,
      last_error: null,
      last: null,
      next_due: "now",
      snapshots: [],
      disk_bytes: 0,
      tools: "pg_dump",
      encryption: { on: false, key_id: null, key_created_at: null },
      unencrypted_snapshots: 0,
      remove_unencrypted_pending: false,
    };
    const target = "D:\Dropbox\RecallSpring backups";
    const calls: { method: string; url: string; body: unknown }[] = [];
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (url.includes("/auth/session")) return json({ user: { id: "u1", username: "owner", timezone: "Europe/Ljubljana", assistant: null, operator: true }, expires_at: "2027-01-01T00:00:00Z" }); // the operator sees backups (ADR-016)
      if (url.includes("/settings/backup/folder/check"))
        return json({
          path: target,
          ok: true,
          sync: "Dropbox",
          checks: [
            { id: "write", level: "ok", text: "RecallSpring can make this folder · 412 GB free" },
            { id: "disk", level: "ok", text: "Another disk than your uploads, so a broken disk does not take both" },
            { id: "sync", level: "ok", text: "Looks like a Dropbox folder: copies leave this computer when Dropbox syncs" },
          ],
        });
      if (url.includes("/settings/backup/folder")) return json({ ...status, location: target, location_source: "settings", sync: "Dropbox", same_disk_as_storage: false });
      if (url.includes("/settings/backup")) return json(status);
      return new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/settings#data"]}>
          <SettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Change" }));
    const form = screen.getByRole("form", { name: "Where backups go" });
    const use = within(form).getByRole("button", { name: "Use this folder" }) as HTMLButtonElement;
    expect(use.disabled).toBe(true); // not before a check
    fireEvent.change(within(form).getByRole("textbox"), { target: { value: target } });
    fireEvent.click(within(form).getByRole("button", { name: "Check folder" }));
    const results = await within(form).findByRole("list", { name: "Folder check" });
    expect(within(results).getByText(/Looks like a Dropbox folder/)).toBeTruthy();
    expect(within(results).getByText(/Encryption is off/)).toBeTruthy();
    expect(use.disabled).toBe(false);
    fireEvent.click(use);
    await waitFor(() => expect(screen.queryByRole("form", { name: "Where backups go" })).toBeNull());
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.url).toContain("/settings/backup/folder");
    expect(put?.body).toEqual({ path: target });
    expect(screen.getByText(/in your Dropbox folder/)).toBeTruthy();
  });

  it("says plainly when the backup disk is not connected (2026-12-17)", async () => {
    const status = {
      enabled: true, location: "/backups", location_source: "server", server_location: "/backups",
      folder_from_web: false, sync: null, can_change: false, same_disk_as_storage: false,
      schedule: { every: "days", days: 1, day_of_month: null, at: "03:00", source: "server" },
      schedule_label: "Daily at 03:00", timezone: "Europe/Ljubljana", keep_last: 7, keeps: "daily_weekly",
      keep_daily: 7, keep_weekly: 4, last_attempt_at: null, last_success_at: null,
      last_error: { code: "backup_folder_missing", message: "is the backup disk connected?", at: "2026-12-17T08:00:00+00:00" },
      last: null, next_due: "now", snapshots: [], disk_bytes: 0, tools: "pg_dump",
      encryption: { on: true, key_id: "6954F17A", key_created_at: "2026-11-27T09:00:00+00:00" },
      unencrypted_snapshots: 0, folder_missing: true, remove_unencrypted_pending: false,
    };
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/auth/session")) return json({ user: { id: "u1", username: "owner", timezone: "Europe/Ljubljana", assistant: null, operator: true }, expires_at: "2027-01-01T00:00:00Z" });
      if (url.includes("/settings/backup")) return json(status);
      return new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/settings#data"]}>
          <SettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText("The backup disk is not connected.")).toBeTruthy();
    expect(screen.queryByText(/The last backup failed/)).toBeNull(); // one clear message, not two
  });

  it("chooses how often backups run, with a custom number of days", async () => {
    const status = {
      enabled: true,
      location: "D:\Backups",
      location_source: "settings",
      server_location: "C:\RS\backups",
      folder_from_web: true,
      sync: null,
      can_change: true,
      same_disk_as_storage: false,
      schedule: { every: "days", days: 1, day_of_month: null, at: "03:00", source: "server" },
      schedule_label: "Daily at 03:00",
      timezone: "Europe/Ljubljana",
      keep_daily: 7,
      keep_weekly: 4,
      keep_last: 7,
      keeps: "daily_weekly",
      last_attempt_at: null,
      last_success_at: null,
      last_error: null,
      last: null,
      next_due: "now",
      snapshots: [],
      disk_bytes: 0,
      tools: "pg_dump",
      encryption: { on: true, key_id: "6954F17A", key_created_at: "2026-11-27T09:00:00+00:00" },
      unencrypted_snapshots: 0,
      remove_unencrypted_pending: false,
    };
    const saved = {
      ...status,
      schedule: { every: "days", days: 10, day_of_month: null, at: "22:30", source: "settings" },
      schedule_label: "Every 10 days at 22:30",
      keeps: "last",
    };
    const calls: { method: string; url: string; body: unknown }[] = [];
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (url.includes("/auth/session")) return json({ user: { id: "u1", username: "owner", timezone: "Europe/Ljubljana", assistant: null, operator: true }, expires_at: "2027-01-01T00:00:00Z" }); // the operator sees backups (ADR-016)
      if (url.includes("/settings/backup/schedule")) return json(saved);
      if (url.includes("/settings/backup")) return json(status);
      return new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/settings#data"]}>
          <SettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Daily at 03:00 · keeps the newest of each of the last 7 days and 4 weeks/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Change how often backups run" }));
    const form = screen.getByRole("form", { name: "How often backups run" });
    expect(within(form).queryByText(/could be lost/)).toBeNull(); // daily
    fireEvent.change(within(form).getByRole("combobox"), { target: { value: "custom" } });
    const daysInput = within(form).getByRole("spinbutton");
    fireEvent.change(daysInput, { target: { value: "120" } });
    expect(within(form).getByRole("alert").textContent).toBe("Choose 1 to 90 days.");
    expect((within(form).getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(daysInput, { target: { value: "10" } });
    fireEvent.change(within(form).getByLabelText("At"), { target: { value: "22:30" } });
    expect(within(form).getByText(/up to 10 days of study records could be lost/)).toBeTruthy();
    expect(within(form).getByText(/Keeps the last 7 backups/)).toBeTruthy();
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("form", { name: "How often backups run" })).toBeNull());
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.url).toContain("/settings/backup/schedule");
    expect(put?.body).toEqual({ every: "days", days: 10, at: "22:30" });
    expect(screen.getByText(/Every 10 days at 22:30 · keeps the last 7 backups/)).toBeTruthy();
  });

  it("turns on encryption only after the recovery key is saved and proved", async () => {
    const identity = "AGE-SECRET-KEY-1EXAMPLEONLYNOTAREALKEYEXAMPLEONLYNOTAREALKEY7XK2";
    const status = {
      enabled: true,
      location: "D:\Dropbox\RS",
      location_source: "settings",
      server_location: "C:\RS\backups",
      folder_from_web: true,
      sync: "Dropbox",
      can_change: true,
      same_disk_as_storage: false,
      schedule: { every: "days", days: 1, day_of_month: null, at: "03:00", source: "server" },
      schedule_label: "Daily at 03:00",
      timezone: "Europe/Ljubljana",
      keep_last: 7,
      keeps: "daily_weekly",
      keep_daily: 7,
      keep_weekly: 4,
      last_attempt_at: null,
      last_success_at: null,
      last_error: null,
      last: null,
      next_due: "now",
      snapshots: [],
      disk_bytes: 0,
      tools: "pg_dump",
      encryption: { on: false, key_id: null, key_created_at: null },
      unencrypted_snapshots: 0,
      remove_unencrypted_pending: false,
    };
    const calls: { method: string; url: string; body: unknown }[] = [];
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (url.includes("/auth/session")) return json({ user: { id: "u1", username: "owner", timezone: "Europe/Ljubljana", assistant: null, operator: true }, expires_at: "2027-01-01T00:00:00Z" }); // the operator sees backups (ADR-016)
      if (url.includes("/settings/backup/key")) return json({ identity, recipient: "age1publichalf", key_id: "AB12CD34" });
      if (url.includes("/settings/backup/encryption"))
        return json({ ...status, encryption: { on: true, key_id: "AB12CD34", key_created_at: "2026-11-27T09:00:00+00:00" } });
      if (url.includes("/settings/backup")) return json(status);
      return new Response(JSON.stringify({ code: "not_found", message: "Not found." }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/settings#data"]}>
          <SettingsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Off · anyone who has the backup folder/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(screen.getByText(/Lose the key and these backups cannot be restored/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Make my recovery key" }));
    expect((await screen.findByLabelText("Recovery key")).textContent).toBe(identity);
    const next = screen.getByRole("button", { name: "Next" }) as HTMLButtonElement;
    expect(next.disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: /somewhere other than this computer/ }));
    fireEvent.click(next);
    const turnOn = screen.getByRole("button", { name: "Turn on encryption" }) as HTMLButtonElement;
    const proof = screen.getByRole("textbox", { name: /last 4 characters/ });
    fireEvent.change(proof, { target: { value: "ZZZZ" } });
    expect(turnOn.disabled).toBe(true);
    fireEvent.change(proof, { target: { value: "7xk2" } });
    expect(turnOn.disabled).toBe(false);
    fireEvent.click(turnOn);
    expect(await screen.findByText(/key AB12CD34 · only your recovery key opens a backup/)).toBeTruthy();
    const put = calls.find((c) => c.method === "PUT" && c.url.includes("/settings/backup/encryption"));
    expect(put?.body).toEqual({ recipient: "age1publichalf", remove_unencrypted: false });
    // the private half never goes back to the server and is gone from the page
    expect(JSON.stringify(calls.map((c) => c.body))).not.toContain("AGE-SECRET-KEY");
    expect(screen.queryByText(identity)).toBeNull();
    expect(screen.getByText(/encrypted · in your Dropbox folder/)).toBeTruthy();
  });
});
