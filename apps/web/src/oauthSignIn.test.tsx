import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { RemoteSteps, SignIns } from "./components/Assistants";
import { ConsentPage } from "./pages/Consent";
import type { ConnectorSettings, ConnectorSignIn, SignInRequest } from "./types";

/** Assistants sign in to RecallSpring (OAuth, ADR-016 §9, mockup approved 2026-12-07). */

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

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function serve(routes: Record<string, unknown>) {
  const calls: { path: string; method: string; body: Record<string, unknown> }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(String(input), "http://localhost").pathname.replace("/api/v1", "");
    const method = init?.method ?? "GET";
    calls.push({ path, method, body: init?.body ? JSON.parse(String(init.body)) : {} });
    const hit = routes[`${method} ${path}`] ?? routes[path];
    if (hit instanceof Response) return hit;
    return hit === undefined ? json({ code: "not_found", message: "Not found." }, 404) : json(hit);
  });
  return calls;
}

function wrap(node: ReactNode, at = "/") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="*" element={node} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const CLAUDE: SignInRequest = {
  assistant: "claude",
  name: "Claude",
  client_name: "Claude",
  known: true,
  on_this_computer: false,
  return_host: "claude.ai",
  username: "ana.k",
  expires_at: "2026-12-07T21:10:00Z",
};

describe("the sign-in page", () => {
  it("names a known assistant, lists what it may do, and goes back with Allow", async () => {
    const calls = serve({
      "POST /oauth/request": CLAUDE,
      "POST /oauth/request/allow": { redirect_to: "https://claude.ai/api/mcp/auth_callback?code=rsa_x&state=s" },
    });
    wrap(<ConsentPage />, "/oauth/consent?request=REQ123");
    expect(await screen.findByRole("heading", { name: "Claude wants to use your RecallSpring" })).toBeTruthy();
    expect(screen.getByText("ana.k")).toBeTruthy();
    expect(screen.getByText(/delete anything, change your settings/)).toBeTruthy();
    expect(screen.getByText(/Its grades are labelled Claude\. Returns you to claude\.ai\./)).toBeTruthy();
    expect(screen.queryByText(/does not know this app/)).toBeNull();
    expect(screen.getByText(/Allow only if you just added RecallSpring in your own Claude\. If someone sent you this link, press Cancel\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Allow" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/oauth/request/allow" && c.body.request === "REQ123")).toBe(true));
    expect(calls.find((c) => c.path === "/oauth/request")?.body).toEqual({ request: "REQ123" }); // in the body, not the address
  });

  it("warns about an app RecallSpring does not know and leads with where it returns", async () => {
    serve({
      "POST /oauth/request": { ...CLAUDE, assistant: "other", name: "Study Buddy", client_name: "Study Buddy", known: false, return_host: "studybuddy.example.net" },
    });
    wrap(<ConsentPage />, "/oauth/consent?request=REQ123");
    expect(await screen.findByRole("heading", { name: "An app calling itself “Study Buddy” wants to use your RecallSpring" })).toBeTruthy();
    expect(screen.getByText(/RecallSpring does not know this app/).textContent).toContain("studybuddy.example.net");
  });

  it("never trusts an app on this computer by its name, and warns", async () => {
    serve({
      "POST /oauth/request": { ...CLAUDE, assistant: "codex", name: "Codex CLI", client_name: "Codex CLI", known: false, on_this_computer: true, return_host: "" },
    });
    wrap(<ConsentPage />, "/oauth/consent?request=REQ123");
    expect(await screen.findByRole("heading", { name: "An app on your computer calling itself “Codex CLI” wants to use your RecallSpring" })).toBeTruthy();
    expect(screen.getByText(/Allow only if you started this sign-in yourself just now, from this app on this computer\./).className).toContain("warn");
    expect(screen.getByText(/Returns you to an app on this computer\./)).toBeTruthy();
  });

  it("warns even for Claude Code, whose address the server verified", async () => {
    serve({ "POST /oauth/request": { ...CLAUDE, on_this_computer: true, return_host: "" } });
    wrap(<ConsentPage />, "/oauth/consent?request=REQ123");
    expect(await screen.findByRole("heading", { name: "Claude wants to use your RecallSpring" })).toBeTruthy();
    expect(screen.getByText(/Allow only if you started this sign-in yourself just now, from Claude on this computer\./).className).toContain("warn");
  });

  it("explains a request that cannot be used, without asking the server", async () => {
    const calls = serve({});
    wrap(<ConsentPage />, "/oauth/consent?problem=redirect_uri");
    expect(screen.getByRole("heading", { name: "This sign-in request cannot be used" })).toBeTruthy();
    expect(screen.getByText(/did not register\. Nothing was shared\./)).toBeTruthy();
    expect(calls).toEqual([]);
  });

  it("says when the request was already answered or expired", async () => {
    serve({ "POST /oauth/request": json({ code: "sign_in_request_gone", message: "Gone." }, 410) });
    wrap(<ConsentPage />, "/oauth/consent?request=OLD");
    expect(await screen.findByRole("heading", { name: "This sign-in request was already answered or expired" })).toBeTruthy();
  });
});

const SETTINGS: ConnectorSettings = {
  limit_percent: 100,
  daily_default: 600,
  daily_limit: 600,
  used_today: 0,
  tokens: [],
  remote_url: "https://study.example.org/mcp",
  remote_from_internet: true,
  sign_in_offered: true,
  sign_ins: [],
};

describe("Settings › Assistants", () => {
  it("sets up Claude with the address only, no token", () => {
    serve({});
    wrap(<RemoteSteps client="claude" c={SETTINGS} />);
    expect(screen.getByText(/Settings › Connectors › Add custom connector/)).toBeTruthy();
    expect(screen.getByText("https://study.example.org/mcp")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Make a token/ })).toBeNull();
    expect(screen.getByText(/No token to copy/)).toBeTruthy();
  });

  it("offers claude.ai's add window with the name and the address filled in", () => {
    serve({});
    wrap(<RemoteSteps client="claude" c={SETTINGS} />);
    const link = screen.getByRole("link", { name: "Add to Claude" });
    expect(link.getAttribute("href")).toBe(
      "https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=RecallSpring&connectorUrl=https%3A%2F%2Fstudy.example.org%2Fmcp",
    );
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(screen.getByRole("button", { name: "Copy address" })).toBeTruthy(); // by hand still works
  });

  it("offers no add link for ChatGPT, Codex or a server Claude cannot reach", () => {
    serve({});
    for (const client of ["chatgpt", "codex"] as const) {
      const { unmount } = wrap(<RemoteSteps client={client} c={SETTINGS} />);
      expect(screen.queryByRole("link", { name: "Add to Claude" })).toBeNull();
      unmount();
    }
    wrap(<RemoteSteps client="claude" c={{ ...SETTINGS, remote_from_internet: false }} />);
    expect(screen.queryByRole("link", { name: "Add to Claude" })).toBeNull();
  });

  it("leads ChatGPT with the app on the computer, and chatgpt.com when the address is on the internet", () => {
    serve({});
    const { unmount } = wrap(<RemoteSteps client="chatgpt" c={SETTINGS} />);
    expect(screen.getByText("Settings › Plugins › MCPs › Add server")).toBeTruthy();
    expect(screen.getByText("Plugins › + › Add custom MCP server")).toBeTruthy();
    expect(screen.queryByText(/Apps & Connectors/)).toBeNull();
    unmount();
    const off = wrap(<RemoteSteps client="chatgpt" c={{ ...SETTINGS, remote_from_internet: false }} />);
    expect(screen.getByText("Settings › Plugins › MCPs › Add server")).toBeTruthy();
    expect(screen.queryByText("Plugins › + › Add custom MCP server")).toBeNull();
    expect(screen.getByText(/chatgpt.com reaches RecallSpring from OpenAI's cloud/)).toBeTruthy();
    off.unmount();
    wrap(<RemoteSteps client="chatgpt" c={{ ...SETTINGS, sign_in_offered: false }} />);
    expect(screen.getByText(/does not offer sign-in at this address/)).toBeTruthy();
  });

  it("counts the ChatGPT app's sign-in as Codex for ChatGPT", async () => {
    const app: ConnectorSignIn = {
      id: "g2",
      assistant: "codex",
      name: "Codex",
      return_host: "",
      verified: false,
      openai_app: true,
      created_at: "2026-12-10T17:30:59Z",
      last_used_at: null,
    };
    serve({ "GET /settings/connector": { ...SETTINGS, sign_ins: [app] } });
    wrap(<RemoteSteps client="chatgpt" c={SETTINGS} auto />);
    expect(await screen.findByText(/Connected: ChatGPT reached RecallSpring/, undefined, { timeout: 5000 })).toBeTruthy();
  });

  it("does not count another app on the computer for ChatGPT", async () => {
    const other: ConnectorSignIn = {
      id: "g3",
      assistant: "codex",
      name: "Codex",
      return_host: "",
      verified: false,
      openai_app: false,
      created_at: "2026-12-10T17:30:59Z",
      last_used_at: null,
    };
    serve({ "GET /settings/connector": { ...SETTINGS, sign_ins: [other] } });
    wrap(<RemoteSteps client="chatgpt" c={{ ...SETTINGS, sign_ins: [other] }} auto />);
    expect(screen.getByRole("status").textContent).toMatch(/Waiting for ChatGPT/);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText(/Connected: ChatGPT/)).toBeNull();
  });

  it("says Claude cannot reach a server that is not on the internet", () => {
    serve({});
    wrap(<RemoteSteps client="claude" c={{ ...SETTINGS, remote_from_internet: false }} />);
    expect(screen.getByText(/not reachable from the internet/)).toBeTruthy();
  });

  it("leads Codex with sign-in and keeps the token steps underneath", () => {
    serve({});
    wrap(<RemoteSteps client="codex" c={SETTINGS} />);
    expect(screen.getAllByText("codex mcp login recallspring").length).toBeGreaterThan(0);
    expect(screen.getByText("Use a token instead")).toBeTruthy();
  });

  it("keeps Antigravity on a token", () => {
    serve({});
    wrap(<RemoteSteps client="antigravity" c={SETTINGS} />);
    expect(screen.getByRole("button", { name: "Make a token for Antigravity" })).toBeTruthy();
  });

  it("lists a sign-in and disconnects it after asking", async () => {
    const g: ConnectorSignIn = {
      id: "g1",
      assistant: "claude",
      name: "Claude",
      return_host: "claude.ai",
      verified: true,
      created_at: "2026-12-07T20:41:00Z",
      last_used_at: "2026-12-07T20:45:00Z",
    };
    const calls = serve({ "POST /settings/connector/sign-ins/g1/end": { id: "g1", ended: true } });
    wrap(<SignIns items={[g]} label="Claude sign-ins" />);
    expect(screen.getByText("Claude · claude.ai")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect Claude" }));
    expect(await screen.findByText(/sign-in from claude\.ai ends at once/)).toBeTruthy();
    const dialog = screen.getByRole("dialog");
    fireEvent.click(Array.from(dialog.querySelectorAll("button")).find((b) => b.textContent === "Disconnect")!);
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/connector/sign-ins/g1/end" && c.method === "POST")).toBe(true));
  });

  it("says an app RecallSpring cannot verify only calls itself by its name", () => {
    serve({});
    const base = { created_at: "2026-12-08T09:00:00Z", last_used_at: null, return_host: "", assistant: "claude" as const };
    wrap(
      <SignIns
        items={[
          { ...base, id: "g1", name: "Claude", verified: false },
          { ...base, id: "g2", name: "Claude Code", verified: true },
        ]}
        label="Claude sign-ins"
      />,
    );
    expect(screen.getByText("An app calling itself Claude · this computer")).toBeTruthy();
    expect(screen.getByText("Claude Code · this computer")).toBeTruthy();
    expect(screen.getAllByText(/cannot check which app this is/)).toHaveLength(1);
  });
});
