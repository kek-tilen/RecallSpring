import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OpenSignUp } from "./components/OpenSignUp";
import { TermsCard } from "./components/Terms";
import { JoinPage } from "./pages/Join";
import { LoginPage } from "./pages/Login";
import { SignUpPage } from "./pages/SignUp";
import type { SignUpState } from "./types";

/** Open sign-up and the terms of use (ADR-016 §1, 2026-12-19). */

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.location.hash = "";
});

const fail = (status: number, code: string, message: string) =>
  new Response(JSON.stringify({ code, message }), { status, headers: { "Content-Type": "application/json" } });

function serve(routes: Record<string, unknown>) {
  const calls: { key: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const key = `${init?.method ?? "GET"} ${String(input).replace(/.*\/api\/v1/, "")}`;
    calls.push({ key, body: init?.body ? JSON.parse(String(init.body)) : null });
    const answer = routes[key];
    const out = typeof answer === "function" ? (answer as () => unknown)() : answer;
    if (out === undefined) return fail(404, "not_found", "Not found.");
    if (out instanceof Response) return out.clone();
    return new Response(JSON.stringify(out), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  return calls;
}

function Elsewhere() {
  const { pathname, search } = useLocation();
  return <p>At {pathname + search}</p>;
}

function show(node: ReactNode, path: string, at: string = path.split("?")[0]!) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={at} element={node} />
          <Route path="*" element={<Elsewhere />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const CONSENT = "/oauth/consent?request=r1";
const open = { needs_setup: false, refusal: null, invitation_requests: true, password_by_email: true, sign_up: true };
const operator = {
  name: "Example Operator",
  contact: "help@example.org",
  contact_kind: "email",
  named: true,
  privacy_url: "https://example.org/privacy/",
  retention_url: "https://example.org/retention/",
  terms: { url: "https://example.org/terms/", version: 3, min_age: 16 },
};
const session = { user: { id: "u3", username: "ana", timezone: "Europe/Ljubljana", assistant: null, operator: false }, expires_at: "2027-01-01T00:00:00Z" };
const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;

function fill() {
  fireEvent.change(screen.getByLabelText(/Sign-in name/), { target: { value: "ana" } });
  fireEvent.change(screen.getByLabelText("Password", { exact: true }), { target: { value: "twelve chars long" } });
  fireEvent.change(screen.getByLabelText("Repeat password", { exact: true }), { target: { value: "twelve chars long" } });
}

async function askForCode() {
  fireEvent.change(await screen.findByLabelText(/^Email address/), { target: { value: "ana@example.org" } });
  fireEvent.click(button("Send code"));
  return screen.findByLabelText(/Code from the message/);
}

describe("The sign-in page", () => {
  it("offers an account while sign-up is open, and keeps where the visitor was going", async () => {
    serve({ "GET /auth/setup": open });
    show(<LoginPage />, `/login?next=${encodeURIComponent(CONSENT)}`);
    const link = await screen.findByRole("link", { name: "Create an account" });
    expect(link.getAttribute("href")).toBe(`/sign-up?next=${encodeURIComponent(CONSENT)}`);
    expect(screen.getByText(/go on connecting your assistant/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Request an invitation" })).toBeNull();
  });
});

describe("Signing up", () => {
  const routes = { "GET /auth/setup": open, "GET /auth/operator": operator, "POST /auth/sign-up/email": { token: "tok" }, "POST /auth/sign-up": session };

  it("confirms the address, then needs both boxes, then starts the first steps", async () => {
    const calls = serve(routes);
    show(<SignUpPage />, "/sign-up");
    const code = await askForCode();
    fill();
    fireEvent.change(code, { target: { value: "123456" } });
    expect(button("Create account").disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("I am at least 16 years old."));
    expect(button("Create account").disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/I accept the terms of use/));
    fireEvent.click(button("Create account"));
    expect(await screen.findByText("At /welcome")).toBeTruthy();
    expect(calls.find((c) => c.key === "POST /auth/sign-up/email")?.body).toEqual({ email: "ana@example.org", token: null });
    expect(calls.find((c) => c.key === "POST /auth/sign-up")?.body).toMatchObject({ token: "tok", email_code: "123456", username: "ana", adult: true, terms_version: 3 });
  });

  it("goes back to the assistant that sent the visitor", async () => {
    serve({ ...routes, "GET /auth/operator": { ...operator, terms: null } });
    show(<SignUpPage />, `/sign-up?next=${encodeURIComponent(CONSENT)}`);
    const code = await askForCode();
    expect(screen.queryByRole("checkbox")).toBeNull(); // a server without terms asks for none
    fill();
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(button("Create account"));
    expect(await screen.findByText(`At ${CONSENT}`)).toBeTruthy();
  });

  it("keeps the same start for another address", async () => {
    const calls = serve(routes);
    show(<SignUpPage />, "/sign-up");
    await askForCode();
    fireEvent.click(button("Use another address"));
    fireEvent.change(screen.getByLabelText(/^Email address/), { target: { value: "other@example.org" } });
    fireEvent.click(button("Send code"));
    expect(await screen.findByText(/Sent to other@example.org/)).toBeTruthy();
    expect(calls.filter((c) => c.key === "POST /auth/sign-up/email")[1]?.body).toEqual({ email: "other@example.org", token: "tok" });
  });

  it("starts with the address again when it took too long", async () => {
    serve({ ...routes, "GET /auth/operator": { ...operator, terms: null }, "POST /auth/sign-up": fail(403, "sign_up_expired", "This took too long.") });
    show(<SignUpPage />, "/sign-up");
    const code = await askForCode();
    fill();
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(button("Create account"));
    expect(await screen.findByText(/This took too long/)).toBeTruthy();
    expect(screen.getByLabelText(/^Email address/)).toBeTruthy();
    expect(button("Send code").disabled).toBe(false);
  });

  it("offers an invitation when it is closed, also when it closes halfway", async () => {
    serve({ ...routes, "GET /auth/setup": { ...open, sign_up: false } });
    show(<SignUpPage />, "/sign-up");
    expect(await screen.findByRole("heading", { name: "New accounts are closed right now" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Request an invitation" })).toBeTruthy();
    cleanup();
    vi.restoreAllMocks();
    serve({ ...routes, "POST /auth/sign-up/email": fail(403, "sign_up_closed", "Closed.") });
    show(<SignUpPage />, "/sign-up");
    fireEvent.change(await screen.findByLabelText(/^Email address/), { target: { value: "ana@example.org" } });
    fireEvent.click(button("Send code"));
    expect(await screen.findByRole("heading", { name: "New accounts are closed right now" })).toBeTruthy();
  });

  it("asks someone with an invitation for the same two boxes", async () => {
    const calls = serve({ "GET /auth/operator": operator, "POST /auth/invitation": { valid: true, email: "none", address: null }, "POST /auth/join": session });
    window.location.hash = "#inv=abcDEF";
    show(<JoinPage />, "/join");
    await screen.findByLabelText(/I accept the terms of use/);
    fill();
    expect(button("Create account").disabled).toBe(true);
    for (const box of screen.getAllByRole("checkbox")) fireEvent.click(box);
    fireEvent.click(button("Create account"));
    expect(await screen.findByText("At /welcome")).toBeTruthy();
    expect(calls.find((c) => c.key === "POST /auth/join")?.body).toMatchObject({ adult: true, terms_version: 3 });
  });
});

describe("Settings › Server › Open sign-up", () => {
  const checks = [
    { key: "mail", ok: true, label: "Email works" },
    { key: "terms", ok: true, label: "The terms of use are published" },
  ];
  const closed: SignUpState = {
    allowed: true, state: "closed", reason: null, text: null, opened_at: null, total: 100, daily: 10, places_taken: 3, places_left: null, day: 0, week: 0, checks,
  };
  const opened: SignUpState = { ...closed, state: "open", opened_at: "2026-12-19T10:00:00Z", total: 25, places_left: 22, day: 2, week: 4 };
  const signIn = { remote_host: null, password_changed_at: null, password_changed: false, passkeys: [], confirmed_until: null };

  it("says how to allow it where the server does not", async () => {
    serve({ "GET /server/sign-up": { ...closed, allowed: false, checks: [] } });
    show(<OpenSignUp />, "/settings");
    expect(await screen.findByText("RS_OPEN_SIGN_UP=true")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("cannot be opened while something is missing", async () => {
    serve({ "GET /server/sign-up": { ...closed, checks: [checks[0], { ...checks[1], ok: false }] }, "GET /auth/passkeys": signIn });
    show(<OpenSignUp />, "/settings");
    expect((await screen.findByRole("button", { name: "Open sign-up" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Missing").parentElement?.textContent).toContain("terms of use");
  });

  it("opens only after the operator confirmed it is them", async () => {
    const calls = serve({
      "GET /server/sign-up": closed,
      "GET /auth/passkeys": signIn,
      "POST /auth/confirm": { ...signIn, confirmed_until: "2030-01-01T00:00:00Z" },
      "POST /server/sign-up/open": opened,
    });
    show(<OpenSignUp />, "/settings");
    fireEvent.change(await screen.findByLabelText("Accounts altogether"), { target: { value: "25" } });
    await waitFor(() => expect(calls.some((c) => c.key === "GET /auth/passkeys")).toBe(true));
    fireEvent.click(button("Open sign-up"));
    fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "my password" } });
    expect(calls.some((c) => c.key === "POST /server/sign-up/open")).toBe(false);
    fireEvent.click(button("Continue"));
    expect(await screen.findByText("Open")).toBeTruthy();
    expect(calls.find((c) => c.key === "POST /server/sign-up/open")?.body).toEqual({ total: 25, daily: 10 });
    expect(screen.getByText(/2 in the last 24 hours of at most 10; 4 in 7 days/)).toBeTruthy();
    expect(screen.getByText(/3 of 25, 22 left/)).toBeTruthy();
  });

  it("says why it is paused, and closes with one click", async () => {
    const calls = serve({
      "GET /server/sign-up": { ...opened, state: "paused", reason: "disk", text: "The learners' disk is 70 % full." },
      "GET /auth/passkeys": signIn,
      "POST /server/sign-up/close": closed,
    });
    show(<OpenSignUp />, "/settings");
    expect(await screen.findByText(/Nobody can sign up right now. The learners' disk is 70 % full/)).toBeTruthy();
    fireEvent.click(button("Close sign-up"));
    expect(await screen.findByText("Closed")).toBeTruthy();
    expect(calls.some((c) => c.key === "POST /server/sign-up/close")).toBe(true);
  });
});

describe("Settings › Account & system › Terms of use", () => {
  it("lets an earlier account accept them", async () => {
    const calls = serve({
      "GET /settings/terms": { terms: operator.terms, due: true, accepted_version: 2, accepted_at: "2026-12-01T10:00:00Z" },
      "POST /settings/terms": { terms: operator.terms, due: false, accepted_version: 3, accepted_at: "2026-12-19T10:00:00Z" },
    });
    show(<TermsCard />, "/settings#terms", "/settings");
    expect(await screen.findByText(/changed since you accepted them/)).toBeTruthy();
    expect(button("Accept").disabled).toBe(true);
    for (const box of screen.getAllByRole("checkbox")) fireEvent.click(box);
    fireEvent.click(button("Accept"));
    expect(await screen.findByText(/You accepted them on 19 Dec 2026/)).toBeTruthy();
    expect(calls.find((c) => c.key === "POST /settings/terms")?.body).toEqual({ adult: true, version: 3 });
  });

  it("is not there on a server without terms", async () => {
    const calls = serve({ "GET /settings/terms": { terms: null, due: false, accepted_version: null, accepted_at: null } });
    show(<TermsCard />, "/settings");
    await waitFor(() => expect(calls.length).toBe(1));
    expect(screen.queryByRole("heading", { name: "Terms of use" })).toBeNull();
  });
});
