import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { SettingsPage } from "./pages/Settings";
import type { AlertSettings, MyRestoreRequests, OperatorRestoreRequests, RestoreRequest } from "./types";

/** Restore from a backup on request, and alerts to the operator's phone (2026-12-08). */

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

const NOW = new Date().toISOString();

function req(over: Partial<RestoreRequest> = {}): RestoreRequest {
  return {
    id: "7f3c2a91-0000-4000-8000-000000000001",
    scope: "course",
    course_name: "Organic Chemistry",
    when: "end of November",
    note: "The notes from week 5 matter most.",
    deleted_on_purpose: false,
    status: "sent",
    operator_note: null,
    result: {},
    result_text: null,
    created_at: NOW,
    updated_at: NOW,
    closed_at: null,
    ...over,
  };
}

interface World {
  mine: MyRestoreRequests;
  operator?: OperatorRestoreRequests;
  alerts?: AlertSettings;
  deleted?: boolean;
}

function setup(hash: string, world: World, operator = false) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    if (url.includes("/auth/session"))
      return json({ user: { id: "u1", username: "maja.k", timezone: "Europe/Ljubljana", assistant: null, operator }, expires_at: "2027-01-01T00:00:00Z" });
    if (url.endsWith("/settings/restore-requests") && method === "POST") {
      world.mine = { ...world.mine, open: req({ ...body, when: body.when }), items: [req({ ...body }), ...world.mine.items] };
      return json(world.mine, 201);
    }
    if (url.includes("/settings/restore-requests/") && url.endsWith("/withdraw")) {
      world.mine = { ...world.mine, open: null, items: [] };
      return json(world.mine);
    }
    if (url.endsWith("/settings/restore-requests")) return json(world.mine);
    if (url.endsWith("/not-possible") && world.operator) {
      world.operator = { waiting: 0, items: [req({ status: "not_possible", operator_note: body.note, closed_at: NOW, username: "maja.k" })] };
      return json(world.operator);
    }
    if (url.endsWith("/server/restore-requests") && world.operator) return json(world.operator);
    if (url.endsWith("/server/alerts/test")) return json({ sent: true, ...world.alerts });
    if (url.endsWith("/server/alerts") && method === "PUT" && world.alerts) {
      if (body.url) world.alerts = { ...world.alerts, set: true, ends_with: body.url.slice(-4) };
      if (body.remove) world.alerts = { ...world.alerts, set: false, ends_with: null };
      if (body.on) world.alerts = { ...world.alerts, kinds: world.alerts.kinds.map((k) => (k.kind in body.on ? { ...k, on: body.on[k.kind] } : k)) };
      return json(world.alerts);
    }
    if (url.endsWith("/server/alerts") && world.alerts) return json(world.alerts);
    if (url.includes("/deleted")) {
      const item = { type: "note", id: "n1", title: "Eigenvalues", course_title: null, deleted_at: NOW, restorable_until: "2099-01-01T00:00:00Z", bytes: 0 };
      return json({ restorable_days: 30, bytes: 0, backup_days: 35, items: world.deleted ? [item] : [] });
    }
    return json({ code: "not_found", message: "Not found." }, 404);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/settings${hash}`]}>
        <Routes>
          <Route path="/settings" element={<SettingsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

describe("Restore from a backup (learner)", () => {
  it("asks for one course, says what cannot come back, and shows the request", async () => {
    const calls = setup("#data", { mine: { items: [], open: null, backup_days: 35 } });
    expect(await screen.findByText(/The server keeps backups for about 5 weeks/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Ask the operator…" }));
    const dialog = screen.getByRole("dialog", { name: "Ask the operator to restore from a backup" });
    const send = within(dialog).getByRole("button", { name: "Send request" }) as HTMLButtonElement;
    expect(send.disabled).toBe(true); // a course needs its name
    expect(within(dialog).getByText(/What you removed with Delete now, or by deleting your account, does not come back/)).toBeTruthy();
    fireEvent.change(within(dialog).getByLabelText(/Name of the course/), { target: { value: " Organic Chemistry " } });
    fireEvent.change(within(dialog).getByLabelText(/Roughly when/), { target: { value: "end of November" } });
    fireEvent.click(send);

    await waitFor(() =>
      expect(calls.find((c) => c.method === "POST" && c.url.endsWith("/settings/restore-requests"))?.body).toEqual({
        scope: "course",
        course_name: "Organic Chemistry",
        when: "end of November",
        note: null,
        deleted_on_purpose: false,
      }),
    );
    const mine = await screen.findByLabelText("Your request");
    expect(within(mine).getByText("Sent", { selector: ".chip" })).toBeTruthy();
    expect(within(mine).getByText(/The operator has been told/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Ask the operator…" })).toBeNull(); // one open request at a time
    fireEvent.click(within(mine).getByRole("button", { name: "Withdraw request" }));
    expect(await screen.findByRole("button", { name: "Ask the operator…" })).toBeTruthy();
  });

  it("everything missing needs no name; Delete now is said, not hidden", async () => {
    const calls = setup("#data", { mine: { items: [], open: null, backup_days: 35 } });
    fireEvent.click(await screen.findByRole("button", { name: "Ask the operator…" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByLabelText(/Everything that is missing/));
    fireEvent.click(within(dialog).getByLabelText(/I removed it myself with Delete now/));
    expect(within(dialog).getByText(/comes back only if the operator agrees/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Send request" }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === "POST")?.body).toMatchObject({ scope: "everything", course_name: null, deleted_on_purpose: true }),
    );
  });

  it("shows what came back, or the operator's reason, until dismissed", async () => {
    const done = req({
      id: "a",
      status: "done",
      closed_at: NOW,
      result_text: "“Organic Chemistry (restored)” from the backup of 26 Nov 2026: 14 notes, 9 files. Review dates worked out again.",
    });
    const no = req({ id: "b", course_name: "Thermodynamics", status: "not_possible", closed_at: NOW, operator_note: "It was removed with Delete now." });
    setup("#data", { mine: { items: [done, no], open: null, backup_days: 35 } });
    expect(await screen.findByText(/Organic Chemistry \(restored\)” from the backup of 26 Nov 2026/)).toBeTruthy();
    expect(screen.getByText("From the operator: “It was removed with Delete now.”")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Dismiss" })).toHaveLength(2);
  });

  it("says so when the server makes no backups", async () => {
    setup("#data", { mine: { items: [], open: null, backup_days: null } });
    expect(await screen.findByText(/This server makes no backups/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Ask the operator…" })).toBeNull();
  });

  it("Recently deleted leads to the request when something older is missing", async () => {
    setup("#data", { mine: { items: [], open: null, backup_days: 35 }, deleted: true });
    fireEvent.click(await screen.findByRole("button", { name: "Open recently deleted" }));
    fireEvent.click(screen.getByRole("button", { name: "Ask the operator to restore it from a backup…" }));
    expect(screen.getByRole("dialog", { name: "Ask the operator to restore from a backup" })).toBeTruthy();
  });
});

describe("Restore requests and alerts (operator)", () => {
  const alerts: AlertSettings = {
    set: false,
    ends_with: null,
    last_sent_at: null,
    kinds: [
      { kind: "restore_request", label: "A learner asks for a restore", on: true },
      { kind: "backup", label: "A backup fails, or none was made for 2 days", on: true },
      { kind: "disk", label: "Disk space is low (below 5 GB)", on: true },
      { kind: "transcriber", label: "The transcriber cannot be reached for 30 minutes", on: false },
    ],
  };

  it("lists a waiting request with the command, and closes it as not possible with a reason", async () => {
    const command = "recallspring restore-learner --request 7f3c2a91 --identity -";
    const calls = setup(
      "#server",
      { mine: { items: [], open: null, backup_days: 35 }, operator: { waiting: 1, items: [req({ username: "maja.k", command })] }, alerts },
      true,
    );
    expect(await screen.findByLabelText("1 restore request waiting")).toBeTruthy();
    const list = await screen.findByRole("list", { name: "Restore requests" });
    expect(within(list).getByText(/maja.k · one course: Organic Chemistry/)).toBeTruthy();
    expect(within(list).getByText(`${command} < recovery-key.txt`)).toBeTruthy();
    expect(within(list).getByText("“The notes from week 5 matter most.”")).toBeTruthy();

    fireEvent.click(within(list).getByRole("button", { name: "Not possible…" }));
    const dialog = screen.getByRole("dialog", { name: "Not possible: tell maja.k why" });
    const close = within(dialog).getByRole("button", { name: "Close the request" }) as HTMLButtonElement;
    expect(close.disabled).toBe(true); // never without a reason
    fireEvent.change(within(dialog).getByLabelText("Message to the learner"), { target: { value: "Removed with Delete now on 20 Nov." } });
    fireEvent.click(close);
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/not-possible"))?.body).toEqual({ note: "Removed with Delete now on 20 Nov." }));
    expect(await screen.findByText("Told the learner: “Removed with Delete now on 20 Nov.”")).toBeTruthy();
  });

  it("saves the alert address as a secret, then offers a test", async () => {
    const calls = setup("#server", { mine: { items: [], open: null, backup_days: 35 }, operator: { waiting: 0, items: [] }, alerts: { ...alerts } }, true);
    const field = (await screen.findByLabelText("ntfy topic or webhook address")) as HTMLInputElement;
    expect(field.type).toBe("password");
    fireEvent.change(field, { target: { value: "https://ntfy.sh/rs-long-random-xwm4" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved · ends …xwm4")).toBeTruthy();
    expect(screen.queryByDisplayValue(/ntfy.sh/)).toBeNull();

    fireEvent.click(screen.getByLabelText("The transcriber cannot be reached for 30 minutes"));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT" && (c.body as { on?: unknown }).on)?.body).toEqual({ on: { transcriber: true } }));
    fireEvent.click(screen.getByRole("button", { name: "Send a test" }));
    expect(await screen.findByText(/Did it arrive on your phone\?/)).toBeTruthy();
  });

  it("the operator's own Data & backups row points to the command, not a request", async () => {
    setup("#data", { mine: { items: [], open: null, backup_days: 35 }, operator: { waiting: 0, items: [] }, alerts }, true);
    expect(await screen.findByText(/You are the operator: restore what is gone for good/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Ask the operator…" })).toBeNull();
  });
});
