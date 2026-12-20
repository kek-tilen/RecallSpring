import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { DriveRow } from "./components/DriveRow";
import { ExportRow } from "./components/ExportRow";
import type { DriveView, ExportView } from "./types";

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
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const both = { google: true, dropbox: true, onedrive: true, folder: false };
const off: DriveView = { available: both, state: "off", provider: null, pending: null };
const on = (over: Partial<DriveView> = {}): DriveView => ({
  available: both,
  state: "ok",
  provider: "google",
  pending: null,
  connected_at: "2026-11-27T09:00:00+00:00",
  folder: "My Drive › RecallSpring",
  mirror: true,
  exports: false,
  files: 3,
  bytes: 5 * 1024 ** 2,
  not_yet: { files: 214, bytes: 1.1 * 1024 ** 3 },
  free_bytes: 9.8 * 1024 ** 3,
  last_success_at: "2026-11-27T09:05:00+00:00",
  progress: null,
  error: null,
  next_try_at: null,
  ...over,
});
const device = { user_code: "WDJB-MJHT", verification_url: "https://www.google.com/device", expires_at: "2026-11-27T09:30:00+00:00", interval: 5 };

const confirmed = { passkeys: [], confirmed_until: new Date(Date.now() + 290_000).toISOString() }; // an export needs it

function serve(first: unknown, routes: Record<string, (body: unknown) => unknown> = {}) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, url, body });
    const hit = Object.entries(routes).find(([p]) => {
      const [want, path] = p.startsWith("PUT ") ? ["PUT", p.slice(4)] : ["POST", p];
      return method === want && url.endsWith(path);
    });
    const out = hit ? hit[1](body) : url.endsWith("/auth/passkeys") ? confirmed : first;
    return new Response(JSON.stringify(out), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  return calls;
}

function show(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}>{node}</QueryClientProvider>);
}

describe("Your cloud folder row", () => {
  it("connects with a code, then copies by itself", async () => {
    let connected = false;
    const calls = serve(off, {
      "/drive/start": () => device,
      "/drive/poll": () => (connected ? { state: "connected", drive: on() } : { state: "pending", drive: off }),
    });
    show(<DriveRow />);
    expect(await screen.findByText("Off · a readable copy of your material in your own Google Drive, Dropbox, OneDrive or a synced folder")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(screen.getByText("Readable at Google, Dropbox or Microsoft, like any file you keep there")).toBeTruthy();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.click(screen.getByRole("button", { name: "Connect Google Drive" }));
    expect(await screen.findByLabelText("Code to enter at Google")).toBeTruthy();
    expect(screen.getByText("WDJB-MJHT")).toBeTruthy();
    connected = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(await screen.findByText(/Connected · folder My Drive › RecallSpring/)).toBeTruthy();
    expect(calls.some((c) => c.url.endsWith("/drive/poll"))).toBe(true);
    expect(screen.getByText(/214 files, 1.1 GB · 9.8 GB free/)).toBeTruthy();
  });

  it("copies what is already here, sets the options and disconnects after asking", async () => {
    const calls = serve(on(), {
      "/drive/copy-existing": () => on({ state: "copying", not_yet: { files: 0, bytes: 0 }, progress: { done_files: 0, total_files: 214, done_bytes: 0, total_bytes: 1 } }),
      "/drive/settings": (b) => on({ exports: (b as { exports?: boolean }).exports ?? false, not_yet: { files: 0, bytes: 0 } }),
      "/drive/disconnect": () => off,
    });
    show(<DriveRow />);
    expect(await screen.findByText(/Connected · 3 files, 5 MB · last copy/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Manage" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(await screen.findByText(/Copying 1 of 214/, { selector: "p" })).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Exports go here too"));
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/drive/settings"))?.body).toEqual({ exports: true }));
    fireEvent.click(screen.getByLabelText("Delete everything RecallSpring made there"));
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText(/This cannot be undone. Your material in RecallSpring stays/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect and delete" }));
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/drive/disconnect"))?.body).toEqual({ delete_files: true }));
  });

  it("says when Google withdrew access", async () => {
    serve(on({ state: "revoked", error: { code: "revoked", message: "Google Drive no longer allows RecallSpring. Your material is safe here; connect again to keep copying.", at: "" } }));
    show(<DriveRow />);
    expect(await screen.findByText("Stopped: Google Drive no longer allows RecallSpring")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Manage" }));
    expect(screen.getByRole("button", { name: "Sign in to Google again" })).toBeTruthy();
  });

  it("connects Dropbox with a pasted code", async () => {
    const pending = { provider: "dropbox" as const, authorize_url: "https://www.dropbox.com/oauth2/authorize?x=1", expires_at: "2026-11-28T09:30:00+00:00" };
    const dropboxOn = on({ provider: "dropbox", folder: "Dropbox › Apps › RecallSpring › Material", free_bytes: null });
    const calls = serve(off, {
      "/drive/dropbox/start": () => pending,
      "/drive/dropbox/finish": () => ({ state: "connected", drive: dropboxOn }),
    });
    show(<DriveRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
    expect(screen.getByText("Dropbox › Apps › RecallSpring › Material › your course")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Connect Dropbox" }));
    const link = await screen.findByRole("link", { name: "Open Dropbox" });
    expect(link.getAttribute("href")).toBe(pending.authorize_url);
    const connect = screen.getByRole("button", { name: "Connect" }) as HTMLButtonElement;
    expect(connect.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Code from Dropbox"), { target: { value: "  sl.code-from-dropbox  " } });
    fireEvent.click(connect);
    expect(await screen.findByText(/Connected · folder Dropbox › Apps › RecallSpring › Material/)).toBeTruthy();
    expect(calls.find((c) => c.url.endsWith("/drive/dropbox/finish"))?.body).toEqual({ code: "sl.code-from-dropbox" });
    expect(screen.getByLabelText("Keep the files in your Dropbox")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Sign in to Dropbox again" })).toBeNull();
  });

  it("says when Dropbox withdrew access and signs in to Dropbox again", async () => {
    const calls = serve(on({ provider: "dropbox", state: "revoked", error: { code: "revoked", message: "Dropbox no longer allows RecallSpring.", at: "" } }), {
      "/drive/dropbox/start": () => ({ provider: "dropbox", authorize_url: "https://www.dropbox.com/oauth2/authorize?x=2", expires_at: "2026-11-28T09:30:00+00:00" }),
    });
    show(<DriveRow />);
    expect(await screen.findByText("Stopped: Dropbox no longer allows RecallSpring")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Manage" }));
    fireEvent.click(screen.getByRole("button", { name: "Sign in to Dropbox again" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/drive/dropbox/start"))).toBe(true));
    expect(await screen.findByRole("link", { name: "Open Dropbox" })).toBeTruthy();
  });

  it("says when a server has only one of them", async () => {
    serve({ ...off, available: { google: false, dropbox: true, onedrive: false, folder: false } });
    show(<DriveRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
    expect((screen.getByRole("button", { name: "Connect Google Drive" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Connect Dropbox" }) as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByRole("button", { name: "Connect OneDrive" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/RS_CLOUD_GOOGLE_CLIENT_ID/)).toBeTruthy();
    expect(screen.getByText(/RS_CLOUD_ONEDRIVE_CLIENT_ID/)).toBeTruthy();
    expect(screen.queryByText(/RS_CLOUD_DROPBOX_APP_KEY/)).toBeNull();
  });

  it("connects OneDrive with a code typed at Microsoft", async () => {
    const msDevice = { provider: "onedrive", user_code: "FAKE1234", verification_url: "https://microsoft.com/devicelogin", expires_at: "2026-11-28T09:30:00+00:00", interval: 5 };
    let connected = false;
    const calls = serve(off, {
      "/drive/onedrive/start": () => msDevice,
      "/drive/poll": () =>
        connected ? { state: "connected", drive: on({ provider: "onedrive", folder: "OneDrive › Apps › RecallSpring › Material" }) } : { state: "pending", drive: off },
    });
    show(<DriveRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
    expect(screen.getByText("OneDrive › Apps › RecallSpring › Material › your course")).toBeTruthy();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.click(screen.getByRole("button", { name: "Connect OneDrive" }));
    expect((await screen.findByLabelText("Code to enter at Microsoft")).textContent).toBe("FAKE1234");
    expect(screen.getByRole("heading", { name: "Sign in to Microsoft" })).toBeTruthy();
    expect(screen.getByText(/only its own folder, Apps › RecallSpring, for a readable copy of your material/)).toBeTruthy();
    connected = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(await screen.findByText(/Connected · folder OneDrive › Apps › RecallSpring › Material/)).toBeTruthy();
    expect(calls.some((c) => c.url.endsWith("/drive/onedrive/start"))).toBe(true);
    expect(screen.getByText(/RecallSpring forgets the sign-in \(you can also remove RecallSpring in your Microsoft account\)/)).toBeTruthy();
  });

  it("says plainly when a school account cannot be used", async () => {
    const msDevice = { provider: "onedrive", user_code: "FAKE1234", verification_url: "https://microsoft.com/devicelogin", expires_at: "2026-11-28T09:30:00+00:00", interval: 5 };
    serve(off, { "/drive/onedrive/start": () => msDevice, "/drive/poll": () => ({ state: "not_supported", drive: off }) });
    show(<DriveRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.click(screen.getByRole("button", { name: "Connect OneDrive" }));
    await screen.findByLabelText("Code to enter at Microsoft");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(await screen.findByText(/does not let RecallSpring use its own folder in OneDrive. Nothing was connected/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Get a new code" })).toBeTruthy();
  });

  it("uses the synced folder the first account chose, in a subfolder of its own", async () => {
    const sf = { path: null, where: "iCloud Drive › RecallSpring", mine: "iCloud Drive › RecallSpring › maja", sync: "iCloud Drive", can_choose: false, suggestions: [] };
    const offered: DriveView = { ...off, available: { ...both, folder: true }, synced_folder: sf };
    const calls = serve(offered, {
      "/drive/folder/connect": () => ({
        state: "connected",
        drive: on({ provider: "folder", folder: "iCloud Drive › RecallSpring › maja", available: offered.available, synced_folder: sf }),
      }),
    });
    show(<DriveRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
    expect(screen.getByText("iCloud Drive › RecallSpring › maja › your course")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^(Choose a|Change the) synced folder$/ })).toBeNull(); // only the first account chooses it
    fireEvent.click(screen.getByRole("button", { name: "Use a synced folder" }));
    expect(screen.getByText(/syncs to the account of whoever runs it, not to yours/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Use the synced folder" }));
    expect(await screen.findByText(/Connected · folder iCloud Drive › RecallSpring › maja/)).toBeTruthy();
    expect(calls.some((c) => c.url.endsWith("/drive/folder/connect"))).toBe(true);
    expect(screen.getByText("Keep the files in the folder")).toBeTruthy();
  });

  it("offers no synced folder on a shared server, not even to the operator", async () => {
    const cloud: DriveView = {
      ...off,
      synced_folder: { path: null, where: null, mine: null, sync: null, can_choose: false, offered: false, suggestions: [] },
    };
    serve(cloud);
    show(<DriveRow />);
    expect(await screen.findByText("Off · a readable copy of your material in your own Google Drive, Dropbox or OneDrive")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(screen.queryByRole("button", { name: "Use a synced folder" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^(Choose a|Change the) synced folder$/ })).toBeNull();
    expect(screen.getByText(/not offered on a shared server: it would be a folder of the server's operator, not yours/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Connect Google Drive" })).toBeTruthy();
  });

  it("lets the first account choose the synced folder", async () => {
    const choosing: DriveView = {
      ...off,
      synced_folder: { path: null, where: null, mine: null, sync: null, can_choose: true, suggestions: [{ app: "iCloud Drive", path: "C:\\Users\\ana\\iCloudDrive" }] },
    };
    const calls = serve(choosing, {
      "/drive/folder/check": () => ({ path: "C:\\Users\\ana\\iCloudDrive\\RecallSpring", ok: true, checks: [{ id: "write", level: "ok", text: "RecallSpring can make this folder" }] }),
      "PUT /drive/folder": () => ({
        ...choosing,
        available: { ...both, folder: true },
        synced_folder: { ...choosing.synced_folder!, where: "iCloud Drive › RecallSpring", mine: "iCloud Drive › RecallSpring › owner", suggestions: [] },
      }),
    });
    show(<DriveRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
    expect((screen.getByRole("button", { name: "Use a synced folder" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Choose a synced folder" }));
    fireEvent.click(screen.getByRole("button", { name: "Use iCloud Drive" }));
    fireEvent.click(screen.getByRole("button", { name: "Check folder" }));
    expect(await screen.findByText("RecallSpring can make this folder")).toBeTruthy();
    expect(screen.getByText(/Learners who use it put their copy in your account, not in/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Use this folder" }));
    expect(await screen.findByText("iCloud Drive › RecallSpring › owner › your course")).toBeTruthy();
    const put = calls.find((c) => c.method === "PUT" && c.url.endsWith("/drive/folder"));
    expect(put?.body).toEqual({ path: "C:\\Users\\ana\\iCloudDrive\\RecallSpring" });
    expect((screen.getByRole("button", { name: "Use a synced folder" }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("Export to the cloud folder", () => {
  const courses = [{ id: "c1", title: "Biology", files: 10, bytes: 300 * 1024 ** 2, notes: 4, answers: 20 }];
  const view = (drive: boolean): ExportView => ({
    courses,
    chats: 0,
    recently_deleted: { items: 0, bytes: 0 },
    current: null,
    last_export_at: null,
    keep_hours: 24,
    drive,
  });

  it("offers To my cloud folder only when it is on", async () => {
    const calls = serve(view(true), { "/exports": () => view(true) });
    show(<ExportRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Export" }));
    expect(screen.getByLabelText(/To my cloud folder/)).toBeTruthy();
    await waitFor(() => expect((screen.getByRole("button", { name: "Make the export" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Make the export" }));
    await waitFor(() => expect((calls.find((c) => c.method === "POST")?.body as { destination: string }).destination).toBe("drive"));
  });

  it("has no choice without it", async () => {
    serve(view(false));
    show(<ExportRow />);
    fireEvent.click(await screen.findByRole("button", { name: "Export" }));
    expect(screen.queryByLabelText(/To my cloud folder/)).toBeNull();
  });
});
