import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { secondCodeReady } from "./components/SecondCode";
import { ServerSettings } from "./components/ServerSettings";
import { SignInLinkDialog } from "./components/SignInLinkDialog";
import { SignInRows } from "./components/SignInRows";
import { codesFile, Qr } from "./components/TwoStepRow";
import { FromEmailPage } from "./pages/FromEmail";
import { SignInLinkPage } from "./pages/Join";
import { LoginPage } from "./pages/Login";
import { NewPasswordPage } from "./pages/NewPassword";
import { SettingsPage } from "./pages/Settings";
import type { SecondStepView, ServerAccount, SignInView } from "./types";

const bytes = (...n: number[]) => new Uint8Array(n).buffer;
let getCred: ReturnType<typeof vi.fn>;

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.open = false;
  };
  getCred = vi.fn(async () => ({
    id: "AQI",
    rawId: bytes(1, 2),
    type: "public-key",
    response: { clientDataJSON: bytes(1), authenticatorData: bytes(3), signature: bytes(4) },
    getClientExtensionResults: () => ({}),
  }));
  vi.stubGlobal("PublicKeyCredential", Object.assign(function PublicKeyCredential() {}, { isConditionalMediationAvailable: async () => false }));
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { get: getCred } });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

type Answer = unknown | ((body: unknown) => unknown);
const refused = (code: string, message: string, status = 403) => new Response(JSON.stringify({ code, message }), { status });

function serve(routes: Record<string, Answer>) {
  const calls: { method: string; path: string; body: Record<string, unknown> | null }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const method = init?.method ?? "GET";
    const path = String(input).replace(/^.*\/api\/v1/, "");
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, path, body });
    const hit = routes[`${method} ${path}`];
    const out = typeof hit === "function" ? (hit as (b: unknown) => unknown)(body) : hit;
    if (out instanceof Response) return out;
    return new Response(JSON.stringify(out ?? { code: "not_found", message: "Not found." }), { status: out ? 200 : 404 });
  });
  return calls;
}

function show(node: React.ReactNode, path = "/settings", hash = "", operator = false) {
  window.location.hash = hash;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(["session"], { user: { username: "ana", operator }, expires_at: "2027-01-01T00:00:00Z" });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={path.split(/[?#]/)[0]} element={node} />
          <Route path="*" element={<p>Elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const session = { user: { id: "u3", username: "ana", operator: false }, expires_at: "2027-01-01T00:00:00Z" };
const passkey = { id: "p1", name: "Laptop", address: "localhost", synced: true, created_at: "2026-11-27T09:00:00Z", last_used_at: null };
const on: Extract<SecondStepView, { on: true }> = {
  on: true,
  turned_on_at: "2026-12-18T09:00:00Z",
  app_added_at: "2026-12-18T09:00:00Z",
  app_readable: true,
  app_stopped: false,
  codes_left: 10,
  codes_total: 10,
  codes_made_at: "2026-12-18T09:00:00Z",
  codes_restored: false,
  few_codes: false,
};
const view = (second_step: SecondStepView, over: Partial<SignInView> = {}): SignInView => ({
  remote_host: null,
  password_changed_at: "2026-12-18T09:00:00Z",
  password_changed: true,
  passkeys: [],
  confirmed_until: new Date(Date.now() + 240_000).toISOString(),
  notices: [],
  second_step,
  ...over,
});
const codes = Array.from({ length: 10 }, (_, i) => `AAAA-BBBB-CCCC-000${i}`);
const setup = { needs_setup: false, refusal: null };
const passkeyOptions = { challenge_id: "c1", options: { challenge: "AQID", rpId: "localhost" } };

function type(label: string | RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));

async function signInWithPassword() {
  await screen.findByLabelText("Username");
  type("Username", "ana");
  type("Password", "a long password");
  click("Sign in");
  await screen.findByRole("heading", { name: "One more step" });
}

describe("Signing in with two steps", () => {
  it("asks for the app's code after the password and goes where the visitor was going", async () => {
    let tries = 0;
    const calls = serve({
      "GET /auth/setup": setup,
      "POST /auth/login": { second_step: { app: true, passkey: false }, minutes: 5 },
      "POST /auth/second-step": () => (++tries === 1 ? refused("second_step_wrong", "That code does not work.") : session),
    });
    show(<LoginPage />, "/login?next=%2Freview");
    await signInWithPassword();
    expect(screen.queryByRole("button", { name: "Use a passkey" })).toBeNull();
    const button = screen.getByRole("button", { name: "Sign in" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    type("Code from your authenticator app", "12 34 56 7");
    expect((screen.getByLabelText("Code from your authenticator app") as HTMLInputElement).value).toBe("123456");
    click("Sign in");
    expect((await screen.findByRole("alert")).textContent).toContain("That code does not work.");
    expect((screen.getByLabelText("Code from your authenticator app") as HTMLInputElement).value).toBe(""); // type the next one
    type("Code from your authenticator app", "654321");
    click("Sign in");
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
    expect(calls.filter((c) => c.path === "/auth/second-step").map((c) => c.body)).toEqual([{ code: "123456" }, { code: "654321" }]);
  });

  it("takes a recovery code instead", async () => {
    const calls = serve({ "GET /auth/setup": setup, "POST /auth/login": { second_step: { app: true, passkey: false } }, "POST /auth/second-step": session });
    show(<LoginPage />, "/login");
    await signInWithPassword();
    click("Use a recovery code instead");
    type(/Recovery code/, "aaaa bbbb cccc 0001");
    click("Sign in");
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
    expect(calls.at(-1)!.body).toEqual({ code: "aaaa bbbb cccc 0001" });
  });

  it("offers the passkey first where the account has one, and only a recovery code besides", async () => {
    const calls = serve({
      "GET /auth/setup": setup,
      "POST /auth/login": { second_step: { app: false, passkey: true } },
      "POST /auth/second-step/passkey/options": passkeyOptions,
      "POST /auth/second-step/passkey": session,
    });
    show(<LoginPage />, "/login");
    await signInWithPassword();
    expect(screen.getByLabelText(/Recovery code/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Use the app instead" })).toBeNull();
    click("Use a passkey");
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
    expect(calls.at(-1)).toMatchObject({ path: "/auth/second-step/passkey", body: { challenge_id: "c1", credential: { rawId: "AQI" } } });
  });

  it("starts again with the password when the time is over", async () => {
    serve({
      "GET /auth/setup": setup,
      "POST /auth/login": { second_step: { app: true, passkey: false } },
      "POST /auth/second-step": refused("second_step_expired", "This sign-in took too long or was ended. Start again."),
    });
    show(<LoginPage />, "/login");
    await signInWithPassword();
    type("Code from your authenticator app", "123456");
    click("Sign in");
    fireEvent.click(await screen.findByRole("button", { name: "Start again" }));
    expect(await screen.findByLabelText("Password")).toBeTruthy();
  });
});

describe("Links for a new password", () => {
  for (const [name, page, api, hash] of [
    ["from a message", <NewPasswordPage key="n" />, "/auth/new-password", "#code=abc"],
    ["from the operator", <SignInLinkPage key="s" />, "/auth/sign-in-link", "#code=abc"],
  ] as const) {
    it(`${name}: also need the second step`, async () => {
      const calls = serve({
        [`POST ${api}`]: { valid: true, username: "ana", second_step: { app: true, passkey: true } },
        [`POST ${api}/passkey/options`]: passkeyOptions,
        [`POST ${api}/use`]: (b: unknown) => ((b as { passkey?: unknown }).passkey ? session : refused("second_step_wrong", "That code does not work.")),
        "GET /auth/passkeys": view(on),
        "GET /settings/connector": { tokens: [] },
      });
      show(page, "/link", hash);
      await screen.findByText(/two-step sign-in on/);
      expect((screen.getByRole("button", { name: "Save with a passkey" }) as HTMLButtonElement).disabled).toBe(true);
      type("New password", "a long new password");
      type("Repeat password", "a long new password");
      expect((screen.getByRole("button", { name: "Save and sign in" }) as HTMLButtonElement).disabled).toBe(true);
      type("Code from your authenticator app", "123456");
      click("Save and sign in");
      expect((await screen.findByRole("alert")).textContent).toContain("That code does not work.");
      expect(calls.at(-1)!.body).toEqual({ code: "abc", new_password: "a long new password", second_code: "123456" });
      click("Save with a passkey");
      await waitFor(() => expect(calls.filter((c) => c.path === `${api}/use`).at(-1)!.body).toMatchObject({ code: "abc", passkey: { challenge_id: "c1" } }));
      expect(calls.filter((c) => c.path === `${api}/use`).at(-1)!.body).not.toHaveProperty("second_code");
    });
  }

  it("do not mention it where it is off", async () => {
    const calls = serve({ "POST /auth/sign-in-link": { valid: true, username: "ana", second_step: null }, "POST /auth/sign-in-link/use": session });
    show(<SignInLinkPage />, "/link", "#code=abc");
    await screen.findByLabelText("New password");
    expect(screen.queryByText(/two-step/i)).toBeNull();
    type("New password", "a long new password");
    type("Repeat password", "a long new password");
    click("Save and sign in");
    expect(await screen.findByText("Elsewhere")).toBeTruthy();
    expect(calls.at(-1)!.body).toEqual({ code: "abc", new_password: "a long new password" });
  });
});

describe("Settings › Two-step sign-in", () => {
  it("is turned on with an app only after the codes are saved", async () => {
    let now = view({ on: false });
    const calls = serve({
      "GET /auth/passkeys": () => now,
      "GET /settings/connector": { tokens: [{ id: "t1", label: "Codex", created_at: "2026-11-27T09:00:00Z", last_used_at: null, revoked_at: null }] },
      "POST /auth/second-step/app": { key: "ABCDEFGHIJKLMNOP", link: "otpauth://totp/x?secret=ABCDEFGHIJKLMNOP", qr: ["10", "01"] },
      "POST /auth/second-step/app/check": () => ({ recovery_codes: codes, sign_in: now }),
      "POST /auth/second-step/saved": () => {
        now = view(on);
        return { signed_out: 2, sign_in: now };
      },
    });
    show(<SignInRows />);
    expect(await screen.findByText(/Off · your password alone/)).toBeTruthy();
    click("Turn on two-step sign-in");
    expect((screen.getByRole("button", { name: "Use my passkey" }) as HTMLButtonElement).disabled).toBe(true); // none yet
    click("Set up an app");
    expect(await screen.findByRole("img", { name: /QR code/ })).toBeTruthy();
    expect(screen.getByText("ABCD EFGH IJKL MNOP")).toBeTruthy();
    expect(screen.getByRole("link", { name: "open the app" }).getAttribute("href")).toContain("otpauth://");
    type(/code the app shows now/, "123456");
    click("Continue");
    const list = await screen.findByRole("list", { name: "Recovery codes" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(10);
    const turnOn = screen.getByRole("button", { name: "Turn on two-step sign-in" }) as HTMLButtonElement;
    expect(turnOn.disabled).toBe(true);
    expect(calls.some((c) => c.path === "/auth/second-step/saved")).toBe(false);
    fireEvent.click(screen.getByRole("checkbox", { name: /I saved them/ }));
    fireEvent.click(turnOn);
    expect(await screen.findByText("Two-step sign-in is on")).toBeTruthy();
    expect(screen.getByText(/2 other browsers signed out/)).toBeTruthy();
    expect(await screen.findByRole("button", { name: "Remove Codex" })).toBeTruthy(); // what else opens the account
    expect(screen.queryByText(codes[0]!)).toBeNull();
  });

  it("is turned on with the passkey that is already there, after confirming", async () => {
    let now = view({ on: false }, { passkeys: [passkey], confirmed_until: null });
    const calls = serve({
      "GET /auth/passkeys": () => now,
      "POST /auth/confirm/passkey/options": passkeyOptions,
      "POST /auth/confirm/passkey": () => (now = view({ on: false }, { passkeys: [passkey] })),
      "POST /auth/second-step/codes": { recovery_codes: codes },
    });
    show(<SignInRows />);
    fireEvent.click(await screen.findByRole("button", { name: "Turn on two-step sign-in" }));
    click("Use my passkey");
    expect(await screen.findByRole("heading", { name: "Confirm it is you" })).toBeTruthy();
    expect(calls.some((c) => c.path === "/auth/second-step/codes")).toBe(false);
    click("Use a passkey instead");
    expect(await screen.findByRole("list", { name: "Recovery codes" })).toBeTruthy();
    click("Cancel");
    expect(screen.queryByRole("list", { name: "Recovery codes" })).toBeNull();
    expect(calls.some((c) => c.path === "/auth/second-step/saved")).toBe(false);
  });

  it("can be turned off after asking, and shows what needs attention", async () => {
    let now = view({ ...on, codes_left: 2, few_codes: true }, { passkeys: [passkey] });
    serve({ "GET /auth/passkeys": () => now, "DELETE /auth/second-step": () => (now = view({ on: false }, { passkeys: [passkey] })) });
    show(<SignInRows />);
    expect(await screen.findByText("On · authenticator app and 1 passkey · 2 recovery codes left")).toBeTruthy();
    expect(screen.getByText("Only 2 recovery codes are left. Make ten new ones.")).toBeTruthy();
    click("Manage two-step sign-in");
    expect(screen.getByRole("button", { name: "Remove the app" })).toBeTruthy();
    click("Turn off…");
    click("Turn it off");
    expect(await screen.findByText(/Off · your password alone/)).toBeTruthy();
  });

  it("asks for a code as well wherever the password confirms that it is them", async () => {
    const start = view(on, { confirmed_until: null });
    const calls = serve({ "GET /auth/passkeys": start, "POST /auth/confirm": view(on), "POST /auth/second-step/codes": { recovery_codes: codes }, "POST /auth/password": view(on) });
    show(<SignInRows />);
    fireEvent.click(await screen.findByRole("button", { name: "Manage two-step sign-in" }));
    click("Make new codes");
    type("Password", "a long password");
    expect((screen.getByRole("button", { name: "Continue" }) as HTMLButtonElement).disabled).toBe(true);
    type("Code from your authenticator app", "123456");
    click("Continue");
    expect(await screen.findByText(/Your earlier codes work until you press the button/)).toBeTruthy();
    expect(calls.find((c) => c.path === "/auth/confirm")!.body).toEqual({ password: "a long password", code: "123456" });
  });

  it("asks for a code when the password is changed", async () => {
    const calls = serve({ "GET /auth/passkeys": view(on, { confirmed_until: null }), "POST /auth/password": view(on) });
    show(<SignInRows />);
    await screen.findByText(/^On ·/);
    click("Change");
    type("Current password", "a long password");
    type("New password", "a newer long password");
    type("New password again", "a newer long password");
    click("Save password");
    expect((await screen.findByRole("alert")).textContent).toContain("code of your second step");
    type("Code from your authenticator app", "123456");
    click("Save password");
    expect(await screen.findByText(/Password changed/)).toBeTruthy();
    expect(calls.at(-1)!.body).toEqual({ current_password: "a long password", code: "123456", new_password: "a newer long password" });
  });

  it("asks the operator for a code before a sign-in link", async () => {
    const calls = serve({ "GET /auth/passkeys": view(on), "POST /auth/confirm": view(on), "POST /server/accounts/u3/sign-in-link": { code: "xyz" } });
    const made = vi.fn();
    show(<SignInLinkDialog account={{ id: "u3", username: "ana" } as ServerAccount} onClose={() => {}} onMade={made} />);
    await screen.findByLabelText("Code from your authenticator app");
    fireEvent.click(screen.getByRole("radio", { name: "In person" }));
    type("Your password", "a long password");
    type("Code from your authenticator app", "123456");
    click("Make the link");
    await waitFor(() => expect(made).toHaveBeenCalledWith("xyz"));
    expect(calls.find((c) => c.path === "/auth/confirm")!.body).toEqual({ password: "a long password", code: "123456" });
  });

  it("tells what happened and what to do", async () => {
    const notice = (id: string, state: "second_step_on" | "second_step_guess") => ({ id, state, at: "2026-12-18T09:00:00Z", expires_at: null, checked: null });
    serve({ "GET /auth/passkeys": view(on, { notices: [notice("n1", "second_step_on"), notice("n2", "second_step_guess")] }) });
    show(<SignInRows />);
    expect(await screen.findByRole("heading", { name: "Two-step sign-in was turned on" })).toBeTruthy();
    expect(screen.getByText(/They did not get in/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "It was me" })).toHaveLength(2);
  });
});

describe("The operator's side", () => {
  const ana = {
    id: "u3",
    username: "ana",
    operator: false,
    created_at: "2026-11-27T09:00:00Z",
    last_active_at: null,
    bytes: 0,
    near_limit: false,
    suspended_at: null,
    invited: false,
    invitation_note: null,
    second_step: true,
    second_step_removal_at: null,
  } as ServerAccount;
  const closed = () => refused("second_step_required", "First turn on two-step sign-in.");

  it("closes the server page until it is on", async () => {
    serve({ "GET /server": closed, "GET /server/invitations": closed, "GET /server/accounts": closed });
    show(<ServerSettings />);
    expect((await screen.findByRole("link", { name: "Set it up" })).getAttribute("href")).toBe("/settings#two-step");
    expect(screen.queryByText("Invitations")).toBeNull();
  });

  it("says why the backups are closed instead of showing refusals", async () => {
    serve({
      "GET /settings/backup": closed,
      "GET /server": closed,
      "GET /server/invitations": closed,
      "GET /server/accounts": closed,
      "GET /server/restore-requests": closed,
      "GET /server/alerts": closed,
    });
    show(<SettingsPage />, "/settings#data", "", true);
    expect(await screen.findByText(/Closed until you turn on two-step sign-in/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Set it up" }).getAttribute("href")).toBe("/settings#two-step");
    fireEvent.click(screen.getByRole("link", { name: "Server" }));
    expect(await screen.findByText("First turn on two-step sign-in")).toBeTruthy();
    expect(screen.queryByText("Restore requests")).toBeNull();
    expect(screen.queryByText("Alerts to your phone")).toBeNull();
  });

  it("says that it is needed and gives no way to turn it off", async () => {
    let now = view({ on: false, required: true });
    serve({ "GET /auth/passkeys": () => now });
    show(<SignInRows />);
    expect(await screen.findByText("Off · needed before you can manage this server")).toBeTruthy();
    cleanup();
    now = view({ ...on, required: true });
    show(<SignInRows />);
    fireEvent.click(await screen.findByRole("button", { name: "Manage two-step sign-in" }));
    expect(screen.getByText("recallspring remove-second-step")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Turn off…" })).toBeNull();
  });

  it("starts the 72 hours for a learner who lost everything, and takes it back", async () => {
    let account = ana;
    const calls = serve({
      "GET /server": refused("later", "Not needed here."),
      "GET /server/invitations": { items: [] },
      "GET /server/accounts": () => ({ items: [account] }),
      "GET /auth/passkeys": view(on),
      "POST /auth/confirm": view(on),
      "POST /server/accounts/u3/second-step-removal": () => {
        account = { ...ana, second_step_removal_at: "2026-12-21T09:00:00Z" };
        return { user_id: "u3", due_at: "2026-12-21T09:00:00Z" };
      },
      "POST /server/accounts/u3/second-step-removal/withdraw": () => {
        account = ana;
        return new Response(null, { status: 204 });
      },
    });
    show(<ServerSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Turn off two-step sign-in for ana" }));
    expect(screen.getByText(/cannot be made faster/)).toBeTruthy();
    await screen.findByLabelText("Code from your authenticator app");
    fireEvent.click(screen.getByRole("radio", { name: "In person" }));
    type("Your password", "a long password");
    type("Code from your authenticator app", "123456");
    click("Start the 72 hours");
    fireEvent.click(await screen.findByRole("button", { name: "Keep two-step sign-in on for ana" }));
    expect(calls.find((c) => c.path.endsWith("second-step-removal"))!.body).toEqual({ checked: "in_person" });
    expect(await screen.findByRole("button", { name: "Turn off two-step sign-in for ana" })).toBeTruthy();
  });
});

describe("The learner hears about it", () => {
  const notice = (state: "removal_waiting" | "removal_done") => ({ id: "n1", state, at: "2026-12-18T09:00:00Z", expires_at: state === "removal_waiting" ? "2026-12-21T09:00:00Z" : null, checked: "in person" });

  it("and stops it in Settings", async () => {
    const calls = serve({ "GET /auth/passkeys": view(on, { notices: [notice("removal_waiting")] }), "POST /auth/notices/n1/stop-removal": view(on) });
    show(<SignInRows />);
    fireEvent.click(await screen.findByRole("button", { name: "Stop it" }));
    expect(await screen.findByText(/Two-step sign-in stays on/)).toBeTruthy();
    expect(calls.at(-1)!.path).toBe("/auth/notices/n1/stop-removal");
  });

  it("and sees what still opens the account once it is off", async () => {
    serve({ "GET /auth/passkeys": view({ on: false }, { passkeys: [passkey], notices: [notice("removal_done")] }), "GET /settings/connector": { tokens: [] } });
    show(<SignInRows />);
    expect(await screen.findByText(/Turn two-step sign-in on again below/)).toBeTruthy();
    expect(await screen.findByRole("button", { name: "Remove Laptop" })).toBeTruthy();
  });

  it("and stops it from the message, signed out", async () => {
    let done = true;
    serve({
      "POST /auth/mail-link": { valid: true, purpose: "cancel_removal", username: "ana", address: null },
      "POST /auth/mail-link/use": () => ({ purpose: "cancel_removal", done, cancelled: done }),
    });
    show(<FromEmailPage />, "/from-email", "#code=abc");
    fireEvent.click(await screen.findByRole("button", { name: "Stop it" }));
    expect(await screen.findByRole("heading", { name: "Two-step sign-in stays on" })).toBeTruthy();
    cleanup();
    done = false;
    show(<FromEmailPage />, "/from-email", "#code=abc");
    fireEvent.click(await screen.findByRole("button", { name: "Stop it" }));
    expect(await screen.findByRole("heading", { name: "It was already turned off" })).toBeTruthy();
  });
});

describe("Small parts", () => {
  it("knows a whole code", () => {
    for (const ok of ["123456", "aaaa-bbbb-cccc-0001", "AAAA BBBB CCCC 0001"]) expect(secondCodeReady(ok)).toBe(true);
    for (const no of ["", "12345", "1234567", "aaaa-bbbb"]) expect(secondCodeReady(no)).toBe(false);
  });

  it("draws the QR code with its quiet border", () => {
    render(<Qr rows={["10", "01"]} label="QR" />);
    const svg = screen.getByRole("img", { name: "QR" });
    expect(svg.getAttribute("viewBox")).toBe("0 0 10 10");
    expect(svg.querySelector("path")!.getAttribute("d")).toBe("M4 4h1v1h-1zM5 5h1v1h-1z");
  });

  it("writes a file that says what the codes are for", () => {
    const text = codesFile(codes, "ana", "study.example.org");
    expect(text).toContain("for ana at study.example.org");
    expect(codes.every((c) => text.includes(c))).toBe(true);
  });
});
