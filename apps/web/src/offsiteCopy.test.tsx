import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { SettingsPage } from "./pages/Settings";
import type { OffsiteView } from "./types";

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

const SAS = "https://rsbackuptest.blob.core.windows.net/recallspring-offsite?sp=cl&se=2027-09-30&sr=c&spr=https&sig=c2VjcmV0";
const inDays = (n: number) => new Date(Date.now() + n * 86_400_000 + 3_600_000).toISOString();

const off: OffsiteView = { state: "off", keep_days: 28, guide: "docs/offsite-azure.md" };

const working: OffsiteView = {
  ...off,
  state: "ok",
  account: "rsbackuptest",
  container: "recallspring-offsite",
  permissions: "cl",
  expires_at: inDays(290),
  days_left: 290,
  ends_soon: false,
  last_success_at: "2026-12-06T03:12:00+00:00",
  last_snapshot: "20261206-030000",
  bytes: 2.1 * 1024 ** 3,
  files: 412,
  copies: 4,
  next_copy_at: "2026-12-13T00:00:00+00:00",
  error: null,
  next_try_at: null,
  progress: null,
};

function status(offsite: OffsiteView, encrypted = true) {
  return {
    enabled: true,
    location: "D:\\Backups",
    location_source: "settings",
    server_location: "C:\\RS\\backups",
    folder_from_web: true,
    sync: null,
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
    encryption: encrypted ? { on: true, key_id: "6954F17A", key_created_at: "2026-11-27T09:00:00+00:00" } : { on: false, key_id: null, key_created_at: null },
    unencrypted_snapshots: 0,
    remove_unencrypted_pending: false,
    cloud: {
      available: { google: true, dropbox: true, onedrive: true, folder: true },
      provider: null,
      connected_at: null,
      state: "off",
      last_success_at: null,
      backups: null,
      bytes: null,
      free_bytes: null,
      error: null,
      next_try_at: null,
      progress: null,
      pending: null,
    },
    offsite,
  };
}

function setup(first: ReturnType<typeof status>, routes: Record<string, (body: unknown, method: string) => unknown> = {}) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, url, body });
    for (const [path, fn] of Object.entries(routes)) if (url.includes(path)) return json(fn(body, method));
    if (url.includes("/deleted")) return json({ restorable_days: 30, items: [] });
    if (url.includes("/auth/session"))
      return json({ user: { id: "u1", username: "owner", timezone: "Europe/Ljubljana", assistant: null, operator: true }, expires_at: "2027-01-01T00:00:00Z" });
    if (url.includes("/settings/backup")) return json(first);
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
  return calls;
}

const row = () => screen.getByRole("heading", { level: 3, name: /^Off-site copy/ }).closest("#offsite-copy") as HTMLElement;

describe("Off-site copy", () => {
  it("sits under Cloud copy and asks for encryption first", async () => {
    setup(status(off, false));
    await screen.findByRole("heading", { level: 3, name: /^Off-site copy/ });
    const titles = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent ?? "");
    expect(titles.findIndex((t) => t.startsWith("Off-site copy"))).toBe(titles.indexOf("Cloud copy") + 1);
    expect(within(row()).getByText(/^Off · a weekly encrypted copy to Azure Blob/)).toBeTruthy();
    expect(within(row()).getByRole("link", { name: "Turn on encryption first" }).getAttribute("href")).toBe("#backup-encryption");
  });

  it("checks the key, then saves it and never shows it again", async () => {
    let current = status(off);
    const calls = setup(current, {
      "/offsite/check": () => ({
        account: "rsbackuptest",
        container: "recallspring-offsite",
        permissions: "cl",
        expires_at: inDays(290),
        test_file: "check/20261208-143000-1a2b.txt",
      }),
      "/backup/offsite": () => {
        current = status({ ...working, state: "copying", last_success_at: null, progress: { snapshot: "20261206-030000", files: 4, done: 1, bytes: 1000, sent: 200 } });
        return current;
      },
    });
    await screen.findByRole("heading", { level: 3, name: /^Off-site copy/ });
    fireEvent.click(within(row()).getByRole("button", { name: "Set up…" }));
    const form = screen.getByRole("form", { name: "Off-site copy to Azure Blob" });
    const input = within(form).getByLabelText("Container SAS address") as HTMLInputElement;
    expect(input.type).toBe("password");
    const save = within(form).getByRole("button", { name: "Save and copy now" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true); // checked first
    fireEvent.change(input, { target: { value: SAS } });
    fireEvent.click(within(form).getByRole("button", { name: "Check" }));
    expect(await within(form).findByText("Storage account rsbackuptest, container recallspring-offsite")).toBeTruthy();
    expect(within(form).getByText(/Test file written \(check\/20261208-143000-1a2b\.txt/)).toBeTruthy();
    expect(within(form).getByText(/Valid until .* \(in 9 months\)/)).toBeTruthy();
    expect(save.disabled).toBe(false);
    fireEvent.change(input, { target: { value: `${SAS}&x=1` } });
    expect(save.disabled).toBe(true); // another address: checked again
    fireEvent.change(input, { target: { value: SAS } });
    fireEvent.click(save);
    expect(await within(row()).findByText(/copying 2 of 4/)).toBeTruthy();
    expect(within(row()).getByText("Copying")).toBeTruthy();
    const put = calls.find((c) => c.method === "PUT" && c.url.endsWith("/settings/backup/offsite"));
    expect(put?.body).toEqual({ url: SAS });
    expect(document.body.innerHTML).not.toContain("c2VjcmV0");
    expect(screen.getByText("add files, list · cannot: read, overwrite, delete")).toBeTruthy(); // the details, after saving
  });

  it("shows a working copy and stops it after a confirm", async () => {
    const calls = setup(status(working), { "/offsite/stop": () => status(off), "/offsite/copy": () => status({ ...working, state: "copying" }) });
    const r = await screen.findByRole("heading", { level: 3, name: /^Off-site copy/ }).then(() => row());
    expect(within(r).getByText("Working")).toBeTruthy();
    expect(within(r).getByText(/Weekly to Azure Blob · rsbackuptest \/ recallspring-offsite · last copy .* \(2\.1 GB, checked\) · next 13 Dec 2026/)).toBeTruthy();
    fireEvent.click(within(r).getByRole("button", { name: "Details" }));
    expect(screen.getByText("About 4 (Azure deletes each after 28 days)")).toBeTruthy();
    expect(screen.getByText("With recovery key 6954F17A (the same as the backups)")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Copy now" }));
    fireEvent.click(screen.getByRole("button", { name: "Stop off-site copy…" }));
    const dialog = screen.getByRole("dialog", { name: "Stop the off-site copy?" });
    expect(within(dialog).getByText(/this server cannot delete them/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Stop off-site copy" }));
    expect(await within(row()).findByRole("button", { name: "Set up…" })).toBeTruthy();
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/offsite/copy"))).toBe(true);
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/offsite/stop"))).toBe(true);
  });

  it("warns before the key ends, then says it is paused", async () => {
    setup(status({ ...working, expires_at: inDays(28), days_left: 28, ends_soon: true }));
    const r = await screen.findByRole("heading", { level: 3, name: /^Off-site copy/ }).then(() => row());
    expect(within(r).getByText("Key ends in 28 days")).toBeTruthy();
    expect(within(r).getByText(/Make a new one in the Azure portal \(same container, Create and List\)/)).toBeTruthy();
    cleanup();
    vi.restoreAllMocks();

    setup(status({ ...working, state: "paused", expires_at: inDays(-2), days_left: -2, ends_soon: true, error: { code: "paused", message: "The key has ended.", at: null } }));
    const p = await screen.findByRole("heading", { level: 3, name: /^Off-site copy/ }).then(() => row());
    expect(within(p).getByText("Paused")).toBeTruthy();
    expect(within(p).getByText(/The access key ended on .*\. The copies already in Azure stay until Azure deletes them \(28 days\)\./)).toBeTruthy();
    expect(within(p).getByText(/Local backups go on as usual/)).toBeTruthy();
    fireEvent.click(within(p).getByRole("button", { name: "Paste a new key…" }));
    expect(screen.getByRole("form", { name: "A new key for the off-site copy" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Copy now" })).toBeNull();
  });

  it("says why a copy failed and when it tries again", async () => {
    setup(
      status({
        ...working,
        state: "failing",
        error: { code: "denied", message: "Azure refused the key (403): it was withdrawn or has ended.", at: null },
        next_try_at: "2026-12-08T18:00:00+00:00",
      }),
    );
    const r = await screen.findByRole("heading", { level: 3, name: /^Off-site copy/ }).then(() => row());
    expect(within(r).getByText("Failed")).toBeTruthy();
    expect(within(r).getByText(/Azure refused the key \(403\)/)).toBeTruthy();
    expect(within(r).getByText(/^Tries again /)).toBeTruthy();
  });
  it("waits for the first encrypted backup without calling it a failure", async () => {
    setup(status({ ...working, state: "waiting", waiting_for: "backup", last_success_at: null, copies: 0, error: null, next_try_at: null }));
    const r = await screen.findByRole("heading", { level: 3, name: /^Off-site copy/ }).then(() => row());
    expect(within(r).getByText("Waiting")).toBeTruthy();
    expect(within(r).queryByText("Failed")).toBeNull();
    expect(within(r).getByText(/waiting for the first encrypted backup/)).toBeTruthy();
    expect(within(r).getByText(/Back up now starts it sooner/)).toBeTruthy();
    expect(within(r).queryByText(/^Tries again /)).toBeNull();
  });
});
