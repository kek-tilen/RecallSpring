import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { routes } from "./routes";
import type { SuspensionView } from "./types";

/** A suspended learner sees one page at every address: why, their data, and the way out (2026-12-20). */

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

const why: SuspensionView = {
  since: "2026-12-20T10:00:00Z",
  ground: "not_allowed",
  ground_text: "Something the terms of use do not allow",
  reason: "Exam papers of another school were shared.\nOn 18 December.",
  delete_at: null,
};
const exportView = { courses: [], chats: 0, recently_deleted: { items: 0, bytes: 0 }, current: null, last_export_at: null, keep_hours: 24, drive: false };

function open(path: string, suspension: SuspensionView | null) {
  const state = { suspended: true, suspension, calls: [] as string[] };
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input).replace(/^.*\/api\/v1/, "");
    state.calls.push(`${init?.method ?? "GET"} ${url}`);
    if (url === "/auth/session")
      return json({ user: { id: "u1", username: "ana", timezone: "Europe/Ljubljana", assistant: null, operator: false, suspended: state.suspended, onboarded_at: null }, expires_at: "2027-01-01T00:00:00Z" });
    if (url === "/auth/suspension") return json({ suspension: state.suspension });
    if (url === "/auth/operator")
      return json({ name: "Example School", contact: "help@example.org", contact_kind: "email", named: true, privacy_url: "https://example.org/p", retention_url: "https://example.org/r", terms: null });
    if (url === "/exports") return json(exportView);
    if (url === "/auth/passkeys") return json({ remote_host: null, password_changed_at: null, password_changed: true, passkeys: [], confirmed_until: null });
    return json({ code: "account_suspended", message: "Suspended." }, 403);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
  return { state, qc };
}

describe("A suspended learner", () => {
  it.each(["/", "/courses/c1", "/settings", "/welcome"])("sees only why and what they can still do at %s", async (path) => {
    const { state } = open(path, why);
    expect(await screen.findByRole("heading", { level: 1, name: "Your account is suspended" })).toBeTruthy();
    expect(await screen.findByText(/Exam papers of another school/)).toBeTruthy();
    expect(screen.getByText(why.ground_text)).toBeTruthy();
    expect(screen.getByText(/A person decided this/)).toBeTruthy();
    expect((await screen.findByRole("link", { name: "help@example.org" })).getAttribute("href")).toBe("mailto:help@example.org");
    expect(await screen.findByRole("button", { name: "Export" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.queryByText(/will be deleted on/)).toBeNull();
    expect(state.calls.some((c) => c.includes("/dashboard"))).toBe(false); // nothing that is refused is asked for
  });

  it("is told the day of the deletion", async () => {
    open("/", { ...why, delete_at: "2027-01-03T10:00:00Z" });
    expect(await screen.findByText("The account will be deleted on 3 Jan 2027")).toBeTruthy();
  });

  it("can delete the account, and is sent to the export above instead of Settings", async () => {
    open("/", why);
    fireEvent.click(await screen.findByRole("button", { name: "Delete my account…" }));
    const dialog = screen.getByRole("dialog", { name: "Delete your account?" });
    expect(within(dialog).queryByRole("link")).toBeNull();
    expect(within(dialog).getByText(/Make an export and download it before/)).toBeTruthy();
  });

  it("is let back into the app when the account is resumed while the page is open", async () => {
    const { state, qc } = open("/", why);
    await screen.findByText(/Exam papers/);
    state.suspended = false;
    state.suspension = null;
    await act(() => qc.refetchQueries({ queryKey: ["suspension"] }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Your account is suspended" })).toBeNull());
  });
});
