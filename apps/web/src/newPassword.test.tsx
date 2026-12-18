import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LoginPage } from "./pages/Login";
import { ForgotPasswordPage, NewPasswordPage } from "./pages/NewPassword";
import type { SignInView } from "./types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.location.hash = "";
});

type Answer = unknown | (() => unknown);

function serve(routes: Record<string, Answer>) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const method = init?.method ?? "GET";
    const path = String(input).replace(/^.*\/api\/v1/, "");
    calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null });
    const hit = routes[`${method} ${path}`];
    const out = typeof hit === "function" ? (hit as () => unknown)() : hit;
    if (out instanceof Response) return out;
    return new Response(JSON.stringify(out ?? { code: "not_found", message: "Not found." }), { status: out ? 200 : 404, headers: { "Content-Type": "application/json" } });
  });
  return calls;
}

function show(node: React.ReactNode, path: string, hash = "") {
  window.location.hash = hash;
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={path.split("?")[0]} element={node} />
          <Route path="*" element={<p>Elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const session = { user: { id: "u3", username: "ana", timezone: "Europe/Ljubljana", assistant: null, operator: false }, expires_at: "2027-01-01T00:00:00Z" };
const passkey = { id: "p1", name: "Old phone", address: "study.example.org", synced: true, created_at: "2026-11-27T09:00:00Z", last_used_at: null };
const signIn = (passkeys: (typeof passkey)[]): SignInView => ({
  remote_host: null,
  password_changed_at: "2026-12-18T09:00:00Z",
  password_changed: true,
  passkeys,
  confirmed_until: null,
  notices: [],
});
const token = { id: "t1", label: "Laptop", client: "codex", created_at: "2026-11-27T09:00:00Z", last_used_at: null, revoked_at: null };

describe("Forgot your password", () => {
  it("is offered only where this server sends email", async () => {
    serve({ "GET /auth/setup": { needs_setup: false, refusal: null, password_by_email: true } });
    show(<LoginPage />, `/login?next=${encodeURIComponent("/review")}`);
    const link = await screen.findByRole("link", { name: "Forgot your password?" });
    expect(link.getAttribute("href")).toBe("/forgot-password?next=%2Freview");
    cleanup();
    serve({ "GET /auth/setup": { needs_setup: false, refusal: null } });
    show(<LoginPage />, "/login");
    await screen.findByRole("button", { name: "Sign in" });
    expect(screen.queryByRole("link", { name: "Forgot your password?" })).toBeNull();
  });

  it("says the same whatever the address is", async () => {
    const calls = serve({ "POST /auth/forgot-password": { accepted: true } });
    show(<ForgotPasswordPage />, "/forgot-password");
    fireEvent.change(screen.getByLabelText(/Email address/), { target: { value: " ana@example.org " } });
    fireEvent.click(screen.getByRole("button", { name: "Send the link" }));
    expect(await screen.findByRole("heading", { name: "Check your mailbox" })).toBeTruthy();
    expect(screen.getByText(/If an account here uses/).textContent).toContain("ana@example.org");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ email: "ana@example.org" });
    expect(screen.getByRole("link", { name: "Back to sign in" }).getAttribute("href")).toBe("/login");
  });
});

describe("The link from the message", () => {
  function fill(repeat = "a long new password") {
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "a long new password" } });
    fireEvent.change(screen.getByLabelText("Repeat password"), { target: { value: repeat } });
  }

  it("sets the password, then shows what else opens the account", async () => {
    let tokens = [token, { ...token, id: "t0", label: "Gone", revoked_at: "2026-12-01T09:00:00Z" }];
    const calls = serve({
      "POST /auth/new-password": { valid: true, username: "ana" },
      "POST /auth/new-password/use": session,
      "GET /auth/passkeys": signIn([passkey]),
      "DELETE /auth/passkeys/p1": signIn([]),
      "GET /settings/connector": () => ({ tokens }),
      "POST /settings/connector/tokens/t1/revoke": () => {
        tokens = [];
        return token;
      },
    });
    show(<NewPasswordPage />, "/new-password", "#code=abcDEF_-123");
    expect(await screen.findByText(/For ana/)).toBeTruthy();
    expect(window.location.hash).toBe(""); // the code does not stay in the address bar
    fill("something else");
    expect((screen.getByRole("button", { name: "Save and sign in" }) as HTMLButtonElement).disabled).toBe(true);
    expect(calls.some((c) => c.path.endsWith("/use"))).toBe(false);
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Save and sign in" }));
    expect(await screen.findByRole("heading", { name: "Your password is changed" })).toBeTruthy();
    expect(calls.find((c) => c.path.endsWith("/use"))?.body).toEqual({ code: "abcDEF_-123", new_password: "a long new password" });
    expect(screen.queryByText("Gone")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Remove Old phone" }));
    await waitFor(() => expect(screen.queryByText("Old phone")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Remove Laptop" }));
    expect(await screen.findByText(/only the new password opens your account/)).toBeTruthy();
    expect(calls.filter((c) => c.path === "/auth/new-password")).toHaveLength(1); // the used link is not asked about again
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
  });

  it("says when it no longer works, also when it was used a moment ago", async () => {
    serve({ "POST /auth/new-password": { valid: false, username: null } });
    show(<NewPasswordPage />, "/new-password", "#code=abc");
    expect(await screen.findByRole("heading", { name: "This link no longer works" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Ask for a new link" }).getAttribute("href")).toBe("/forgot-password");
    cleanup();
    serve({
      "POST /auth/new-password": { valid: true, username: "ana" },
      "POST /auth/new-password/use": () => new Response(JSON.stringify({ code: "password_link_invalid", message: "This link no longer works: it was used." }), { status: 403 }),
    });
    show(<NewPasswordPage />, "/new-password", "#code=abc");
    await screen.findByText(/For ana/);
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Save and sign in" }));
    expect(await screen.findByText(/it was used/)).toBeTruthy();
  });

  it("asks nothing of the server without a code", async () => {
    const calls = serve({});
    show(<NewPasswordPage />, "/new-password");
    expect(await screen.findByRole("heading", { name: "This link no longer works" })).toBeTruthy();
    expect(calls).toEqual([]);
  });
});
