import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { solveCheck, type CheckTask } from "./browserCheck";
import { IDEAS, RecallWarmUp } from "./components/RecallWarmUp";
import { RequestInvitationPage } from "./pages/Join";
import { ForgotPasswordPage } from "./pages/NewPassword";
import { SignUpPage } from "./pages/SignUp";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

// Made by the server's library (altcha 2.6.0): create_challenge("PBKDF2/SHA-256", 10, counter=7, …).
const TASK: CheckTask = {
  challenge: {
    parameters: {
      algorithm: "PBKDF2/SHA-256",
      cost: 10,
      keyLength: 32,
      keyPrefix: "8c0df1d1b91375699abbb2691bfc1d67",
      nonce: "2ba12072527b62cd9857247c4d3b0365",
      salt: "e1e18a96fe1650919386a24389869b04",
      keySignature: "472495826ca22aab138b5aa70dba6e61ef1a1db87b25c33e68b551b6d508c71b",
      data: { until: 1893456000 },
    } as CheckTask["challenge"]["parameters"],
    signature: "17a82c02d10c4175b8f328868754119791dca3503826b77a7c79d7d312468e0d",
  },
  until: 1893456000,
};

type Answer = unknown | (() => unknown);

function serve(routes: Record<string, Answer>) {
  const calls: { method: string; path: string; body: Record<string, unknown> | null }[] = [];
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

function show(node: React.ReactNode, path: string) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={path} element={node} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const refused = (code: string) =>
  new Response(JSON.stringify({ code, message: "The browser check did not pass. Try again." }), { status: 422, headers: { "Content-Type": "application/json" } });

const decoded = (payload: unknown) => JSON.parse(atob(String(payload))) as { challenge: unknown; solution: { counter: number; derivedKey: string } };

const setup = (more: Record<string, unknown> = {}) => ({ needs_setup: false, refusal: null, sign_up: true, password_by_email: true, invitation_requests: true, check: true, ...more });

describe("The browser check", () => {
  it("finds the counter the server's library chose, and sends its task back unchanged", async () => {
    const payload = decoded(await solveCheck(TASK));
    expect(payload.solution.counter).toBe(7);
    expect(payload.solution.derivedKey.startsWith(TASK.challenge.parameters.keyPrefix)).toBe(true);
    expect(payload.challenge).toEqual(TASK.challenge);
  });

  it("starts when the address is typed and goes with the form", async () => {
    const calls = serve({ "GET /auth/setup": setup(), "GET /auth/check": TASK, "POST /auth/sign-up/email": { token: "tok" } });
    show(<SignUpPage />, "/sign-up");
    const field = await screen.findByRole("textbox", { name: /^email address/i });
    fireEvent.focus(field);
    await waitFor(() => expect(calls.some((c) => c.path === "/auth/check")).toBe(true));
    fireEvent.change(field, { target: { value: "new@example.org" } });
    fireEvent.click(screen.getByRole("button", { name: "Send code" }));
    await waitFor(() => expect(calls.find((c) => c.path === "/auth/sign-up/email")).toBeTruthy());
    const body = calls.find((c) => c.path === "/auth/sign-up/email")!.body!;
    expect(decoded(body.check).solution.counter).toBe(7);
    expect(body).not.toHaveProperty("website");
    expect(calls.filter((c) => c.path === "/auth/check")).toHaveLength(1); // the one prepared while typing
  });

  it("takes a new task once when the server says the answer was too late", async () => {
    let posts = 0;
    const calls = serve({
      "GET /auth/setup": setup(),
      "GET /auth/check": TASK,
      "POST /auth/forgot-password": () => (++posts === 1 ? refused("check_expired") : { accepted: true }),
    });
    show(<ForgotPasswordPage />, "/forgot-password");
    fireEvent.change(await screen.findByRole("textbox", { name: /^email address/i }), { target: { value: "ana@example.org" } });
    fireEvent.click(screen.getByRole("button", { name: "Send the link" }));
    expect(await screen.findByRole("heading", { name: "Check your mailbox" })).toBeTruthy();
    expect(calls.filter((c) => c.path === "/auth/check")).toHaveLength(2);
    expect(calls.filter((c) => c.path === "/auth/forgot-password")).toHaveLength(2);
  });

  it("is not asked for where the server does not want it", async () => {
    const calls = serve({ "GET /auth/setup": setup({ check: false }), "POST /auth/invitation-request": { accepted: true } });
    show(<RequestInvitationPage />, "/request-invitation");
    const field = await screen.findByRole("textbox", { name: /^email address/i });
    fireEvent.focus(field);
    fireEvent.change(field, { target: { value: "asks@example.org" } });
    fireEvent.click(screen.getByRole("button", { name: "Request invitation" }));
    expect(await screen.findByRole("heading", { name: "Invitation requested" })).toBeTruthy();
    expect(calls.some((c) => c.path === "/auth/check")).toBe(false);
    expect(calls.find((c) => c.path === "/auth/invitation-request")!.body).toEqual({ email: "asks@example.org" });
  });

  it("says so in a browser that cannot do it", async () => {
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto), randomUUID: () => "00000000-0000-4000-8000-000000000000" });
    serve({ "GET /auth/setup": setup() });
    show(<ForgotPasswordPage />, "/forgot-password");
    expect(await screen.findByText(/cannot finish the check/)).toBeTruthy();
    fireEvent.change(screen.getByRole("textbox", { name: /^email address/i }), { target: { value: "ana@example.org" } });
    expect((screen.getByRole("button", { name: "Send the link" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("sends the hidden field only when something filled it in", async () => {
    const calls = serve({ "GET /auth/setup": setup(), "GET /auth/check": TASK, "POST /auth/invitation-request": { accepted: true } });
    show(<RequestInvitationPage />, "/request-invitation");
    fireEvent.change(await screen.findByRole("textbox", { name: /^email address/i }), { target: { value: "asks@example.org" } });
    const hidden = document.querySelector<HTMLInputElement>('input[name="rs_extra"]')!;
    expect(hidden.tabIndex).toBe(-1);
    expect(hidden.closest("[aria-hidden='true']")).toBeTruthy();
    fireEvent.change(hidden, { target: { value: "https://spam.example" } });
    fireEvent.click(screen.getByRole("button", { name: "Request invitation" }));
    await waitFor(() => expect(calls.find((c) => c.path === "/auth/invitation-request")).toBeTruthy());
    expect(calls.find((c) => c.path === "/auth/invitation-request")!.body).toMatchObject({ website: "https://spam.example" });
  });
});

describe("Recall while the code arrives", () => {
  const sequence = (...values: number[]) => {
    let i = 0;
    return () => values[i++ % values.length]!;
  };

  it("has ten different ideas", () => {
    expect(IDEAS).toHaveLength(10);
    expect(new Set(IDEAS.map(([name]) => name)).size).toBe(10);
    expect(new Set(IDEAS.map(([, meaning]) => meaning)).size).toBe(10);
  });

  it("shows three, asks for one of them by its meaning, and Again brings another", () => {
    render(<RecallWarmUp random={sequence(0.1, 0.7, 0.3, 0.9, 0.5, 0.2, 0.8, 0.4, 0.6, 0.05)} />);
    const cards = screen.getAllByRole("listitem");
    expect(cards).toHaveLength(3);
    const names = cards.map((c) => c.querySelector("strong")!.textContent!);
    fireEvent.click(screen.getByRole("button", { name: "I've read them" }));
    const question = screen.getByText(/^“/).textContent!.slice(1, -1);
    const asked = IDEAS.find(([, meaning]) => meaning === question)![0];
    expect(names).toContain(asked);
    expect(screen.queryByText(IDEAS.find(([n]) => n === asked)![0], { selector: "strong" })).toBeNull(); // the cards are gone
    fireEvent.click(screen.getByRole("button", { name: asked }));
    expect(screen.getByText(`Right: ${asked.toLowerCase()}.`)).toBeTruthy();
    expect(screen.getByText(/RecallSpring plans this for you/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Again" }));
    fireEvent.click(screen.getByRole("button", { name: "I've read them" }));
    expect(screen.getByText(/^“/).textContent!.slice(1, -1)).not.toBe(question);
  });

  it("says the answer when the pick was wrong, and can be skipped", () => {
    render(<RecallWarmUp random={sequence(0.5)} />);
    fireEvent.click(screen.getByRole("button", { name: "I've read them" }));
    const question = screen.getByText(/^“/).textContent!.slice(1, -1);
    const asked = IDEAS.find(([, meaning]) => meaning === question)![0];
    const wrong = screen.getAllByRole("button").find((b) => b.textContent && b.textContent !== asked && b.textContent !== "Skip")!;
    fireEvent.click(wrong);
    expect(screen.getByText(`It was ${asked.toLowerCase()}.`)).toBeTruthy();
    expect(screen.getByText(/Trying first helps even when you miss/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Again" }));
    fireEvent.click(screen.getByRole("button", { name: "Skip" }));
    expect(screen.getByText("Recall warm-up skipped.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try it after all" }));
    expect(screen.getByRole("button", { name: "I've read them" })).toBeTruthy();
  });
});
