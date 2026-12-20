import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { JoinPage, RequestInvitationPage, SignInLinkPage } from "./pages/Join";
import { SettingsPage } from "./pages/Settings";

beforeAll(() => {
  // jsdom has no <dialog> methods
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
  window.location.hash = "";
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const status = {
  disk: { used_bytes: 41 * 1024 ** 3, total_bytes: 250 * 1024 ** 3, share: 0.164, state: "ok", tell_at: 0.7, stop_at: 0.8 },
  accounts: { count: 2, max: 2000, average_bytes: 50 * 1024 ** 2, allowance_bytes: 2 * 1024 ** 3 },
  invitations: { open: 1, stopped: null, days: 7 },
  deployment: "cloud",
  background: {
    worker: "running",
    waiting: 12,
    learners: 3,
    longest_wait_seconds: 240,
    last_backup_at: new Date().toISOString(),
    limited_today: { times: 2, learners: 1 },
    requests_per_minute: 300,
  },
};
const invitations = {
  items: [
    { id: "i1", note: "Ana (biology group)", created_at: "2026-12-06T13:00:00Z", expires_at: "2026-12-13T13:00:00Z", state: "waiting", used_at: null, used_by: null },
    { id: "i2", note: "Marko", created_at: "2026-12-02T10:00:00Z", expires_at: "2026-12-09T10:00:00Z", state: "used", used_at: "2026-12-03T10:00:00Z", used_by: "marko.k" },
  ],
};
const accounts = {
  items: [
    { id: "u1", username: "owner", operator: true, created_at: "2026-11-19T10:00:00Z", last_active_at: new Date().toISOString(), bytes: 1_400_000_000, near_limit: false, suspended_at: null, invited: false, invitation_note: null },
    { id: "u2", username: "marko.k", operator: false, created_at: "2026-12-03T10:00:00Z", last_active_at: null, bytes: 88 * 1024 ** 2, near_limit: false, suspended_at: null, invited: true, invitation_note: "Marko" },
  ],
};

const now = new Date().toISOString();
const app = (id: string, name: string, learners: number, blocked = false) => ({
  id,
  client_id: `rsoc_${id}…kP2`,
  name,
  kind: "registered",
  created_at: "2026-12-09T10:00:00Z",
  last_sign_in_at: now,
  learners,
  blocked,
});
const oauthApps = {
  offered: true,
  groups: [
    { key: "claude", title: "Claude", known: true, host: "claude.ai", on_learners_computers: false, registrations: 2, learners: 2, assistants: { claude: 2 }, last_sign_in_at: now, host_blocked: false, blocked: false, clients: [app("c1", "Claude", 1), app("c2", "Claude", 1)], more: 0 },
    { key: "local", title: "Apps on learners' computers", known: false, host: "", on_learners_computers: true, registrations: 2, learners: 2, assistants: { codex: 1, other: 1 }, last_sign_in_at: now, host_blocked: false, blocked: false, clients: [app("l1", "Codex", 1)], more: 0 },
    { key: "host:studyhelper.example", title: "An app calling itself Study Helper", known: false, host: "studyhelper.example", on_learners_computers: false, registrations: 1, learners: 1, assistants: { other: 1 }, last_sign_in_at: now, host_blocked: false, blocked: false, clients: [app("s1", "Study Helper", 1)], more: 0 },
  ],
  blocked_hosts: [{ host: "c1aude-login.example", created_at: "2026-12-09T10:00:00Z", by: "operator" }],
  protected_hosts: ["claude.ai", "claude.com", "chatgpt.com"],
};

function settings(operator: boolean, extra: Record<string, unknown> = {}) {
  const calls: { method: string; url: string; body?: string }[] = [];
  let requests = [{ id: "r1", email: "learner@example.org", created_at: "2026-12-16T10:00:00Z" }];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ method, url, body: init?.body as string | undefined });
    if (url.includes("/auth/session")) return json({ user: { id: "u1", username: "owner", timezone: "Europe/Ljubljana", assistant: null, operator }, expires_at: "2027-01-01T00:00:00Z" });
    if (url.endsWith("/server/invitations") && method === "POST")
      return json({ id: "i3", note: "Sara", created_at: "2026-12-07T10:00:00Z", expires_at: "2026-12-14T10:00:00Z", state: "waiting", used_at: null, used_by: null, code: "abcDEF123_-xyz" }, 201);
    if (url.endsWith("/sign-in-link")) return json({ user_id: "u2", expires_at: "2026-12-08T10:00:00Z", code: "resetCODE456" }, 201);
    if (url.endsWith("/suspend")) return json({ ...accounts.items[1], suspended_at: "2026-12-07T10:00:00Z" });
    if (url.endsWith("/auth/confirm")) return json({ remote_host: null, password_changed_at: "2026-11-19T10:00:00Z", password_changed: true, passkeys: [], confirmed_until: "2027-01-01T00:00:00Z" });
    if (url.endsWith("/auth/passkeys")) return json({ remote_host: null, password_changed_at: "2026-11-19T10:00:00Z", password_changed: true, passkeys: [], confirmed_until: null });
    if (/\/(resume|keep|plan-deletion)$/.test(url)) return json(accounts.items[1]);
    if (url.endsWith("/delete")) return new Response(null, { status: 204 });
    if (url.endsWith("/server/invitations")) return json(invitations);
    if (url.endsWith("/server/invitation-requests")) return json({ items: requests });
    if (url.endsWith("/server/invitation-requests/r1") && method === "DELETE") {
      requests = [];
      return new Response(null, { status: 204 });
    }
    if (url.endsWith("/server/accounts")) return json(accounts);
    if (url.endsWith("/server/oauth-apps/block")) return json({ ...oauthApps, ended: 1 });
    if (url.endsWith("/server/oauth-apps")) return json(oauthApps);
    if (url.endsWith("/server")) return json({ ...status, ...extra });
    return json({ code: "not_found", message: "Not found." }, 404);
  });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/settings#server"]}>
        <SettingsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

describe("Settings › Server (ADR-016)", () => {
  it("lets the operator remove a Cloud invitation request after handling it", async () => {
    settings(true);
    fireEvent.click(await screen.findByRole("button", { name: "Remove request for learner@example.org" }));
    const dialog = screen.getByRole("dialog", { name: "Remove invitation request?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove request" }));
    expect(await screen.findByText("No requests waiting.")).toBeTruthy();
  });
  it("shows the operator how full the server is, the invitations and the accounts", async () => {
    settings(true);
    expect(await screen.findByText(/Learners' disk:/)).toBeTruthy();
    expect(screen.getByRole("meter", { name: "Learners' disk used" }).getAttribute("aria-valuenow")).toBe("16");
    expect(screen.getByText("Waiting · until 13 Dec 2026")).toBeTruthy();
    expect(screen.getByText("Used by marko.k · 3 Dec 2026")).toBeTruthy();
    expect(screen.getByText("From the invitation for Marko")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Suspend owner" })).toBeNull(); // not the operator's own account
  });

  it("shows the background work in numbers only (ADR-016 §7)", async () => {
    settings(true);
    const card = (await screen.findByRole("heading", { name: "Background work" })).closest("section, div")!.parentElement!;
    const text = card.textContent ?? "";
    expect(text).toContain("12 jobs from 3 learners");
    expect(text).toContain("4 min");
    expect(text).toMatch(/last backup today \d\d:\d\d/);
    expect(text).toContain("2 times (1 learner)");
    expect(within(card).getByText("Running")).toBeTruthy();
  });

  it("makes a link that is shown once and sends only the note", async () => {
    const calls = settings(true);
    fireEvent.click(await screen.findByRole("button", { name: "New invitation" }));
    fireEvent.change(screen.getByLabelText(/Who is it for/), { target: { value: "Sara" } });
    fireEvent.click(screen.getByRole("button", { name: "Make link" }));
    expect(await screen.findByText(`${window.location.origin}/join#inv=abcDEF123_-xyz`)).toBeTruthy();
    expect(screen.getByText(/The link is shown only now/)).toBeTruthy();
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/server/invitations"));
    expect(JSON.parse(post!.body!)).toEqual({ note: "Sara" });
  });

  it("asks why before suspending", async () => {
    const calls = settings(true);
    fireEvent.click(await screen.findByRole("button", { name: "Suspend marko.k" }));
    const dialog = screen.getByRole("dialog", { name: "Suspend marko.k?" });
    expect(within(dialog).getByText(/Nothing is deleted/)).toBeTruthy();
    const go = within(dialog).getByRole<HTMLButtonElement>("button", { name: "Suspend" });
    fireEvent.click(within(dialog).getByLabelText("Another reason"));
    expect(go.disabled).toBe(true); // the learner reads what happened, so it has to be there
    fireEvent.change(within(dialog).getByLabelText(/What happened/), { target: { value: " Shared the account with a class. " } });
    fireEvent.click(go);
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/server/accounts/u2/suspend"))).toBe(true));
    const sent = calls.find((c) => c.url.endsWith("/suspend"));
    expect(JSON.parse(sent!.body!)).toEqual({ ground: "other", reason: "Shared the account with a class.", closed: false });
  });

  it("makes a sign-in link only after the operator says how they checked and confirms it is them", async () => {
    const calls = settings(true);
    fireEvent.click(await screen.findByRole("button", { name: "Sign-in link for marko.k" }));
    const dialog = screen.getByRole("dialog", { name: "Make a sign-in link for marko.k?" });
    const make = within(dialog).getByRole<HTMLButtonElement>("button", { name: "Make the link" });
    fireEvent.change(within(dialog).getByLabelText("Your password"), { target: { value: "operator words" } });
    expect(make.disabled).toBe(true); // how they checked is asked for, not guessed
    fireEvent.click(within(dialog).getByLabelText("In person"));
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    fireEvent.click(make);
    expect(await screen.findByText(`${window.location.origin}/sign-in-link#code=resetCODE456`)).toBeTruthy();
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts.map((c) => c.url.replace(/^.*\/api\/v1/, ""))).toEqual(["/auth/confirm", "/server/accounts/u2/sign-in-link"]);
    expect(JSON.parse(posts[1]?.body ?? "{}")).toEqual({ checked: "in_person" });
  });

  const remove = async () => {
    fireEvent.click(await screen.findByRole("button", { name: "Delete the account marko.k" }));
    const dialog = screen.getByRole("dialog", { name: "Delete the account marko.k?" });
    fireEvent.change(within(dialog).getByLabelText(/Type their sign-in name/), { target: { value: "marko.k" } });
    fireEvent.change(within(dialog).getByLabelText("Your password"), { target: { value: "operator words" } });
    return dialog;
  };
  const posts = (calls: { method: string; url: string; body?: string }[]) =>
    calls.filter((c) => c.method === "POST").map((c) => [c.url.replace(/^.*\/api\/v1/, ""), JSON.parse(c.body ?? "{}")]);

  it("deletes a learner's account in 14 days, with a reason", async () => {
    const calls = settings(true);
    const dialog = await remove();
    expect(screen.queryByRole("button", { name: "Delete the account owner" })).toBeNull();
    const go = within(dialog).getByRole<HTMLButtonElement>("button", { name: /^Delete on \d/ });
    expect(go.disabled).toBe(true);
    fireEvent.click(within(dialog).getByLabelText("Material that may not be kept here"));
    fireEvent.change(within(dialog).getByLabelText(/What happened/), { target: { value: "Whole books were uploaded." } });
    fireEvent.click(go);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Delete the account marko.k?" })).toBeNull());
    expect(posts(calls)[1]).toEqual([
      "/server/accounts/u2/plan-deletion",
      { username: "marko.k", suspend: { ground: "content", reason: "Whole books were uploaded.", closed: false } },
    ]);
    expect(screen.queryByText(/Deleted the account marko.k/)).toBeNull(); // not yet
  });

  it("deletes it at once only for one of three reasons", async () => {
    const calls = settings(true);
    const dialog = await remove();
    fireEvent.click(within(dialog).getByLabelText("Now"));
    expect(within(dialog).getByText(/This cannot be undone/)).toBeTruthy();
    const go = within(dialog).getByRole<HTMLButtonElement>("button", { name: "Delete now" });
    fireEvent.click(within(dialog).getByLabelText("The law does not let it wait"));
    expect(go.disabled).toBe(true); // then the learner is told why
    fireEvent.click(within(dialog).getByLabelText("They asked me to"));
    fireEvent.click(go);
    expect(await screen.findByText(/Deleted the account marko.k/)).toBeTruthy();
    expect(posts(calls)).toEqual([
      ["/auth/confirm", { password: "operator words" }],
      ["/server/accounts/u2/delete", { username: "marko.k", why: "asked" }],
    ]);
  });

  it("shows why an account is suspended and when it goes, and takes the deletion back", async () => {
    const before = accounts.items[1]!;
    const suspension = { ground: "safety", reason: "It sent thousands of requests.", closed: true, delete_at: "2027-01-03T10:00:00Z" };
    accounts.items[1] = { ...before, suspended_at: "2026-12-20T10:00:00Z", suspension } as never;
    try {
      const calls = settings(true);
      const row = (await screen.findByText("marko.k")).closest("tr")!;
      expect(row.textContent).toContain("Closed completely");
      expect(row.textContent).toContain("Will be deleted on 3 Jan 2027");
      expect(row.textContent).toContain("It sent thousands of requests.");
      fireEvent.click(screen.getByRole("button", { name: "Do not delete marko.k" }));
      await waitFor(() => expect(posts(calls)[0]?.[0]).toBe("/server/accounts/u2/keep"));
      fireEvent.click(screen.getByRole("button", { name: "Resume marko.k" }));
      const dialog = screen.getByRole("dialog", { name: "Resume marko.k?" });
      fireEvent.click(within(dialog).getByRole("button", { name: "Resume" })); // the old password stops working by default
      await waitFor(() => expect(posts(calls)[1]).toEqual(["/server/accounts/u2/resume", { new_password: true }]));
    } finally {
      accounts.items[1] = before;
    }
  });

  it("filters the empty accounts nobody used for 60 days", async () => {
    const items: unknown[] = accounts.items;
    items.push({ ...accounts.items[1], id: "u9", username: "empty.one", invited: false, invitation_note: null, joined_by: "sign_up", empty_unused: true });
    settings(true);
    const row = (await screen.findByText("empty.one")).closest("tr")!;
    expect(row.textContent).toContain("Signed up");
    fireEvent.click(screen.getByLabelText("Only empty accounts, unused for 60 days (1)"));
    expect(screen.getByText("empty.one")).toBeTruthy();
    expect(screen.queryByText("marko.k")).toBeNull();
    items.pop();
  });

  it("is not there for a learner", async () => {
    const calls = settings(false);
    expect(await screen.findByRole("heading", { level: 2, name: "Study" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Server" })).toBeNull();
    expect(calls.some((c) => c.url.includes("/server"))).toBe(false);
  });
});

it("sends just the contact email and confirms the Cloud invitation request", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
    String(input).endsWith("/auth/invitation-request") ? json({ accepted: true }, 202) : json({}, 404),
  );
  page(<RequestInvitationPage />, "/request-invitation?next=%2Foauth%2Fconsent%3Frequest%3Dr1", "");
  const back = () => screen.getByRole("link", { name: "Back to sign in" }).getAttribute("href");
  expect(back()).toBe("/login?next=%2Foauth%2Fconsent%3Frequest%3Dr1");
  fireEvent.change(screen.getByLabelText("Email address"), { target: { value: "learner@example.org" } });
  fireEvent.click(screen.getByRole("button", { name: "Request invitation" }));
  expect(await screen.findByRole("heading", { name: "Invitation requested" })).toBeTruthy();
  expect(back()).toBe("/login?next=%2Foauth%2Fconsent%3Frequest%3Dr1");
  const post = fetch.mock.calls.find(([url]) => String(url).endsWith("/auth/invitation-request"));
  expect(JSON.parse(String(post?.[1]?.body))).toEqual({ email: "learner@example.org" });
});

function page(element: React.ReactElement, path: string, hash: string) {
  window.history.replaceState(null, "", `${path}${hash}`);
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={path.split("?")[0]} element={element} />
          <Route path="*" element={<p>Elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Invitation and sign-in link pages", () => {
  it("takes the code out of the address and makes the account", async () => {
    const bodies: Record<string, unknown> = {};
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      bodies[url.replace(/.*\/api\/v1/, "")] = JSON.parse(String(init?.body ?? "null"));
      if (url.endsWith("/auth/invitation")) return json({ valid: true });
      if (url.endsWith("/auth/join")) return json({ user: { id: "u3", username: "ana.b", timezone: "Europe/Ljubljana", assistant: null, operator: false }, expires_at: "2027-01-01T00:00:00Z" }, 201);
      return json({}, 404);
    });
    page(<JoinPage />, "/join", "#inv=abcDEF123_-xyz");
    expect(window.location.hash).toBe("");
    expect(await screen.findByRole("heading", { name: "You are invited" })).toBeTruthy();
    const name = screen.getByLabelText(/Sign-in name/);
    expect(screen.getByText(/Capitals do not make a different name/)).toBeTruthy();
    fireEvent.change(name, { target: { value: "Ana.B" } }); // stored in small letters (ADR-016 §10)
    expect(screen.getByText(/Saved in small letters: you sign in as/).querySelector("strong")?.textContent).toBe("ana.b");
    fireEvent.change(name, { target: { value: "ana.b" } });
    expect(screen.queryByText(/Saved in small letters/)).toBeNull();
    const password = screen.getByLabelText("Password", { exact: true }) as HTMLInputElement;
    const repeat = screen.getByLabelText("Repeat password", { exact: true }) as HTMLInputElement;
    fireEvent.change(password, { target: { value: "twelve chars long" } });
    fireEvent.change(repeat, { target: { value: "twelve chars long" } });
    expect([password.type, repeat.type]).toEqual(["password", "password"]);
    fireEvent.click(screen.getByRole("button", { name: "Show password" }));
    expect([password.type, repeat.type]).toEqual(["text", "password"]);
    fireEvent.click(screen.getByRole("button", { name: "Show repeated password" }));
    fireEvent.click(screen.getByRole("button", { name: "Hide password" }));
    expect([password.type, repeat.type]).toEqual(["password", "text"]);
    const zone = screen.getByLabelText("Time zone") as HTMLSelectElement;
    const detected = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    expect(zone.value).toBe(detected);
    expect(zone.options[0]?.value).toBe(detected);
    expect(zone.options.length).toBeGreaterThan(20);
    fireEvent.change(zone, { target: { value: "Europe/London" } });
    expect(zone.options[0]?.value).toBe(detected);
    fireEvent.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("Elsewhere")).toBeTruthy(); // on to the first-run steps
    expect(bodies["/auth/join"]).toMatchObject({
      code: "abcDEF123_-xyz", username: "ana.b", password: "twelve chars long", timezone: "Europe/London",
    });
  });

  it("says why a used invitation cannot be used", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => json({ valid: false }));
    page(<JoinPage />, "/join", "#inv=usedCODE");
    expect(await screen.findByRole("heading", { name: "This invitation cannot be used" })).toBeTruthy();
  });

  it("greets the learner by name and saves the new password", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/auth/sign-in-link")) return json({ valid: true, username: "marko.k" });
      if (url.endsWith("/auth/sign-in-link/use")) return json({ user: { id: "u2", username: "marko.k", timezone: "Europe/Ljubljana", assistant: null }, expires_at: "2027-01-01T00:00:00Z" });
      return json({}, 404);
    });
    page(<SignInLinkPage />, "/sign-in-link", "#code=resetCODE456");
    expect(await screen.findByText("For marko.k. This link works once.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: "a new passphrase" } });
    fireEvent.change(screen.getByLabelText("Repeat password"), { target: { value: "a new passphrase" } });
    fireEvent.click(screen.getByRole("button", { name: "Save and sign in" }));
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
  });
});

describe("Settings › Server › Apps that sign in (OG6)", () => {
  it("lists the apps that sign in and asks before blocking one (OG6)", async () => {
    const calls = settings(true);
    const claude = await screen.findByRole("button", { name: "Claude" });
    expect(claude.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("2 · Codex 1, other 1")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Block Claude" })).toBeNull(); // a known assistant: never blocked as a whole
    expect(screen.getByRole("button", { name: "End all sign-ins of Claude" })).toBeTruthy();
    fireEvent.click(claude);
    expect(screen.getByRole("button", { name: "Block rsoc_c1…kP2" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Block An app calling itself Study Helper" }));
    const dialog = screen.getByRole("dialog", { name: "Block “Study Helper”?" });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Also block its return address/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Block" }));
    expect(await screen.findByText("1 sign-in ended.")).toBeTruthy();
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/server/oauth-apps/block"));
    expect(JSON.parse(post!.body!)).toEqual({ group: "host:studyhelper.example", also_host: true });
    expect(screen.getByText("c1aude-login.example")).toBeTruthy();
  });

  it("warns about a proxy that is not trusted", async () => {
    settings(true, { proxy_warning: { address: "172.18.0.1" } });
    expect(await screen.findByText(/The limits cannot see your learners' addresses/)).toBeTruthy();
    expect(screen.getByText("172.18.0.1")).toBeTruthy();
  });
});
