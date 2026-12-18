import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { ServerSettings } from "./components/ServerSettings";
import { SignInRows } from "./components/SignInRows";
import { FromEmailPage } from "./pages/FromEmail";
import { JoinPage } from "./pages/Join";
import type { EmailView, ServerMail, SignInView } from "./types";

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

type Call = { method: string; path: string; body: unknown };
type Answer = unknown | ((body: unknown) => unknown);

const problem = (status: number, code: string, message: string) => new Response(JSON.stringify({ code, message }), { status, headers: { "Content-Type": "application/json" } });

function serve(routes: Record<string, Answer>): Call[] {
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const method = init?.method ?? "GET";
    const path = String(input).replace(/^.*\/api\/v1/, "");
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, path, body });
    const hit = routes[`${method} ${path}`];
    if (hit === undefined) return problem(404, "not_found", "Not found.");
    const out = typeof hit === "function" ? hit(body) : hit;
    return out instanceof Response ? out : new Response(JSON.stringify(out), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  return calls;
}

function show(node: React.ReactNode, path = "/page", hash = "") {
  window.location.hash = hash;
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={path} element={node} />
          <Route path="*" element={<p>Elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const none: EmailView = { offered: true, required: true, address: null, confirmed_at: null, pending: null };
const ana: EmailView = { ...none, address: "ana@example.org", confirmed_at: "2026-12-18T10:00:00Z" };
const view = (email: EmailView | undefined, confirmed = false): SignInView => ({
  remote_host: null,
  password_changed_at: "2026-11-20T09:00:00Z",
  password_changed: false,
  passkeys: [],
  confirmed_until: confirmed ? new Date(Date.now() + 240_000).toISOString() : null,
  notices: [],
  email,
});

describe("Settings › Sign-in › Email", () => {
  it("adds an address: you again, then the code", async () => {
    let wrong = true;
    const calls = serve({
      "GET /auth/passkeys": view(none),
      "POST /auth/confirm": view(none, true),
      "POST /auth/email": view({ ...none, pending: { address: "ana@example.org", expires_at: "2026-12-18T10:30:00Z" } }, true),
      "POST /auth/email/confirm": () => {
        if (!wrong) return view(ana, true);
        wrong = false;
        return problem(403, "mail_code_wrong", "That is not the code from the message. Check it and try again.");
      },
    });
    show(<SignInRows />);
    fireEvent.click(await screen.findByRole("button", { name: "Add email" }));
    fireEvent.change(screen.getByLabelText("Email address"), { target: { value: " ana@example.org " } });
    fireEvent.click(screen.getByRole("button", { name: "Send code" }));
    expect(screen.getByText(/Before your email address is changed/)).toBeTruthy();
    expect(calls.some((c) => c.path === "/auth/email")).toBe(false); // nothing is sent before you confirmed
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    const code = (await screen.findByLabelText(/Code from the message/)) as HTMLInputElement;
    expect(calls.find((c) => c.path === "/auth/email")?.body).toEqual({ email: "ana@example.org" });
    fireEvent.change(code, { target: { value: "123 45" } });
    expect((screen.getByRole("button", { name: "Confirm" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(code, { target: { value: "123 456" } });
    expect(code.value).toBe("123456");
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/That is not the code/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/ana@example.org · confirmed 18 Dec 2026/)).toBeTruthy();
    expect(screen.queryByLabelText(/Code from the message/)).toBeNull();
  });

  it("can be removed only where an account does not need one", async () => {
    const calls = serve({ "GET /auth/passkeys": view({ ...ana, required: false }, true), "DELETE /auth/email": view({ ...none, required: false }, true) });
    show(<SignInRows />);
    fireEvent.click(await screen.findByRole("button", { name: "Change email" }));
    expect(screen.getByText(/can undo it for 7 days/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove the address" }));
    expect(await screen.findByText(/None · optional/)).toBeTruthy();
    expect(calls.some((c) => c.method === "DELETE")).toBe(true);
    cleanup();
    serve({ "GET /auth/passkeys": view(ana, true) });
    show(<SignInRows />);
    fireEvent.click(await screen.findByRole("button", { name: "Change email" }));
    expect(screen.queryByRole("button", { name: "Remove the address" })).toBeNull();
  });

  it("asks whether an address that was put back is the learner's", async () => {
    const back = { ...ana, put_back: true };
    const notice = { id: "n1", state: "put_back" as const, at: "2026-12-18T10:00:00Z", expires_at: null, checked: null };
    const calls = serve({
      "GET /auth/passkeys": { ...view(back), notices: [notice] },
      "POST /auth/confirm": { ...view(back, true), notices: [notice] },
      "POST /auth/email/keep": view(ana, true),
    });
    show(<SignInRows />);
    expect(await screen.findByText(/waits for you to confirm it/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Your earlier email address was put back" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "It is mine, keep it" }));
    expect(calls.some((c) => c.path === "/auth/email/keep")).toBe(false); // you again first
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText(/ana@example.org · confirmed 18 Dec 2026/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Your earlier email address was put back" })).toBeNull();
  });

  it("is not there when this RecallSpring sends no email", async () => {
    serve({ "GET /auth/passkeys": view({ ...none, offered: false, required: false }) });
    show(<SignInRows />);
    expect(await screen.findByText(/the fallback when a passkey/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Email" })).toBeNull();
  });
});

describe("Joining", () => {
  const session = { user: { id: "u3", username: "ana", timezone: "Europe/Ljubljana", assistant: null, operator: false }, expires_at: "2027-01-01T00:00:00Z" };

  function fill() {
    fireEvent.change(screen.getByLabelText(/Sign-in name/), { target: { value: "ana" } });
    fireEvent.change(screen.getByLabelText("Password", { exact: true }), { target: { value: "twelve chars long" } });
    fireEvent.change(screen.getByLabelText("Repeat password", { exact: true }), { target: { value: "twelve chars long" } });
  }

  it("confirms the address before the account is made", async () => {
    const calls = serve({
      "POST /auth/invitation": { valid: true, cloud: true, email: "code", address: null },
      "POST /auth/join/email": { sent: true },
      "POST /auth/join": session,
    });
    show(<JoinPage />, "/join", "#inv=abcDEF");
    fireEvent.change(await screen.findByLabelText(/^Email address/), { target: { value: "ana@example.org" } });
    expect(screen.queryByLabelText(/Sign-in name/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Send code" }));
    const code = await screen.findByLabelText(/Code from the message/);
    fill();
    const create = screen.getByRole("button", { name: "Create account" }) as HTMLButtonElement;
    expect(create.disabled).toBe(true);
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(create);
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
    expect(calls.find((c) => c.path === "/auth/join/email")?.body).toEqual({ code: "abcDEF", email: "ana@example.org" });
    expect(calls.find((c) => c.path === "/auth/join")?.body).toMatchObject({ code: "abcDEF", email_code: "123456" });
  });

  it("asks for no code when the invitation came by email", async () => {
    const calls = serve({ "POST /auth/invitation": { valid: true, cloud: true, email: "known", address: "ana@example.org" }, "POST /auth/join": session });
    show(<JoinPage />, "/join", "#inv=abcDEF");
    expect(await screen.findByText("ana@example.org")).toBeTruthy();
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
    expect(calls.find((c) => c.path === "/auth/join")?.body).not.toHaveProperty("email_code");
  });
});

describe("A link from a message", () => {
  it("changes nothing until the button is pressed", async () => {
    const calls = serve({
      "POST /auth/mail-link": { valid: true, purpose: "undo", username: "ana", address: "ana@example.org" },
      "POST /auth/mail-link/use": { purpose: "undo", done: true, cancelled: false },
    });
    show(<FromEmailPage />, "/from-email", "#code=abcDEF_-1");
    expect(await screen.findByRole("heading", { name: "Put your address back?" })).toBeTruthy();
    expect(window.location.hash).toBe("");
    expect(calls.map((c) => c.path)).toEqual(["/auth/mail-link"]);
    fireEvent.click(screen.getByRole("button", { name: "Put it back" }));
    expect(await screen.findByRole("heading", { name: "Your address is back" })).toBeTruthy();
    expect(calls.at(-1)?.body).toEqual({ code: "abcDEF_-1" });
  });

  it("cancels a sign-in link, or says it was too late", async () => {
    const links = { "POST /auth/mail-link": { valid: true, purpose: "cancel_link", username: "ana", address: null } };
    serve({ ...links, "POST /auth/mail-link/use": { purpose: "cancel_link", done: true, cancelled: true } });
    show(<FromEmailPage />, "/from-email", "#code=abc");
    fireEvent.click(await screen.findByRole("button", { name: "Cancel the link" }));
    expect(await screen.findByRole("heading", { name: "The link is cancelled" })).toBeTruthy();
    cleanup();
    serve({ ...links, "POST /auth/mail-link/use": { purpose: "cancel_link", done: false, cancelled: false } });
    show(<FromEmailPage />, "/from-email", "#code=abc");
    fireEvent.click(await screen.findByRole("button", { name: "Cancel the link" }));
    expect(await screen.findByRole("heading", { name: "The link was already used" })).toBeTruthy();
  });

  it("says when the link no longer works", async () => {
    serve({ "POST /auth/mail-link": { valid: false, purpose: null, username: null, address: null } });
    show(<FromEmailPage />, "/from-email", "#code=abc");
    expect(await screen.findByRole("heading", { name: "This link no longer works" })).toBeTruthy();
    cleanup();
    const calls = serve({});
    show(<FromEmailPage />, "/from-email");
    expect(await screen.findByRole("heading", { name: "This link no longer works" })).toBeTruthy();
    expect(calls).toEqual([]);
  });
});

describe("Settings › Server with email", () => {
  const mail: ServerMail = {
    set: true,
    problem: null,
    from: "account@mail.example.org",
    host: "smtp.example.org",
    sent_today: 4,
    waiting: 0,
    late: 0,
    failed_today: 0,
    limit: 300,
    test_to_you: true,
  };
  const invitation = (more: object) => ({ id: "i1", note: null, created_at: "2026-12-18T09:00:00Z", expires_at: "2026-12-25T09:00:00Z", state: "waiting", used_at: null, used_by: null, email: null, mail: null, ...more });

  function server(m: ServerMail, more: Record<string, Answer> = {}) {
    const calls = serve({
      "GET /server": {
        disk: { used_bytes: 1, total_bytes: 10, share: 0.1, state: "ok", tell_at: 0.7, stop_at: 0.8 },
        accounts: { count: 1, max: null, average_bytes: 1, allowance_bytes: 10 },
        invitations: { open: 0, stopped: null, days: 7 },
        deployment: "cloud",
        mail: m,
      },
      "GET /server/invitations": { items: [] },
      "GET /server/accounts": { items: [] },
      "GET /server/invitation-requests": { items: [{ id: "r1", email: "new@example.org", created_at: "2026-12-17T10:00:00Z" }] },
      ...more,
    });
    show(<ServerSettings />);
    return calls;
  }

  it("answers a request by email in one step", async () => {
    const calls = server(mail, { "POST /server/invitations": { ...invitation({ email: "new@example.org", mail: "waiting" }), code: null } });
    fireEvent.click(await screen.findByRole("button", { name: "Invite new@example.org" }));
    const dialog = screen.getByRole("dialog", { name: "New invitation" });
    expect((within(dialog).getByLabelText("Their email address") as HTMLInputElement).value).toBe("new@example.org");
    fireEvent.click(within(dialog).getByRole("button", { name: "Send invitation" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "New invitation" })).toBeNull());
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ note: null, email: "new@example.org", request_id: "r1" });
  });

  it("still gives a link to copy", async () => {
    const calls = server(mail, { "POST /server/invitations": { ...invitation({}), code: "abcDEF" } });
    fireEvent.click(await screen.findByRole("button", { name: "New invitation" }));
    fireEvent.click(screen.getByLabelText("I copy the link and send it myself"));
    expect(screen.queryByLabelText("Their email address")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Make link" }));
    expect(await screen.findByText(`${window.location.origin}/join#inv=abcDEF`)).toBeTruthy();
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ note: null });
  });

  it("shows how an emailed invitation went", async () => {
    server(mail, { "GET /server/invitations": { items: [invitation({ email: "a@example.org", mail: "sent" }), invitation({ id: "i2", email: "b@example.org", note: "Bor", mail: "failed" })] } });
    expect(await screen.findByText("emailed")).toBeTruthy();
    expect(screen.getByText("a@example.org")).toBeTruthy();
    expect(screen.getByText("email not delivered")).toBeTruthy();
  });

  it("sends the operator a test and says what is wrong", async () => {
    server(mail, { "POST /server/mail/test": () => problem(502, "mail_not_delivered", "The mail server cannot be reached. Check RS_SMTP_HOST and RS_SMTP_PORT.") });
    fireEvent.click(await screen.findByRole("button", { name: "Send me a test" }));
    expect(await screen.findByText(/The mail server cannot be reached/)).toBeTruthy();
    expect(screen.getByText(/4 messages sent of at most 300/)).toBeTruthy();
  });

  it("takes the operator to their own address first", async () => {
    server({ ...mail, test_to_you: false });
    const link = await screen.findByRole("link", { name: "Add your own address first" });
    expect(link.getAttribute("href")).toBe("/settings#sign-in");
    expect((screen.getByRole("button", { name: "Send me a test" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("says when email is off, half set up or stuck", async () => {
    server({ ...mail, set: false, host: null, from: null });
    expect(await screen.findByText(/This RecallSpring sends no email; everything else works/)).toBeTruthy();
    expect(await screen.findByRole("button", { name: "Copy email" })).toBeTruthy(); // requests are answered by hand
    cleanup();
    server({ ...mail, set: false, problem: "Set RS_MAIL_FROM, the address the messages come from." });
    expect(await screen.findByText(/only half set up/)).toBeTruthy();
    cleanup();
    server({ ...mail, waiting: 2, late: 2, test_to_you: false });
    expect(await screen.findByText("Messages are stuck")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Send me a test" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
