import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { ChatGptSignIn, type ChatGptStatus } from "./components/ChatGpt";
import { GradingInApp } from "./components/GradingInApp";
import { JoinPage } from "./pages/Join";
import type { GradingConnection, GradingSettings } from "./types";

/** AI in Cloud (ADR-016 §8, mockup approved 2026-12-07). */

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
    return hit === undefined ? json({ code: "not_found", message: "Not found." }, 404) : json(hit);
  });
  return calls;
}

function wrap(node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

const ALL: GradingSettings = {
  configured: false,
  providers: ["azure_openai", "openai", "openai_compatible", "anthropic_api", "foundry_anthropic"],
  allow_private_urls: false,
};
const CLOUD: GradingSettings = { ...ALL, providers: ["anthropic_api", "foundry_anthropic", "azure_openai", "openai"], cloud: true };

async function openSetup() {
  fireEvent.click(await screen.findByRole("button", { name: /Set up grading/ }));
  return within(screen.getByRole("form", { name: "Set up grading with your key" }));
}

describe("Grading with your key: providers", () => {
  it("offers OpenAI at its one address, with no address field", async () => {
    const calls = serve({ "/settings/grading": ALL, "PUT /settings/grading": ALL });
    wrap(<GradingInApp />);
    const form = await openSetup();
    expect(form.getByRole("button", { name: "Other" })).toBeTruthy();
    fireEvent.click(form.getByRole("button", { name: "OpenAI" }));
    expect(form.queryByLabelText("Base URL")).toBeNull();
    expect(form.getByText(/From platform\.openai\.com › API keys\./)).toBeTruthy();
    expect(form.getByText(/Stored encrypted on your RecallSpring server/)).toBeTruthy();
    expect(form.getByText(/Set a budget\s+at OpenAI/)).toBeTruthy();
    fireEvent.change(form.getByLabelText("Model"), { target: { value: "gpt-5-mini" } });
    fireEvent.change(form.getByLabelText(/API key/), { target: { value: "sk-proj-SECRET" } });
    expect((form.getByRole("radio", { name: /when I ask/ }) as HTMLInputElement).checked).toBe(true);
    expect(form.getByText(/Each answer goes to OpenAI as soon as you save it, and each one can cost you money/)).toBeTruthy();
    fireEvent.click(form.getByRole("radio", { name: /right away/ }));
    fireEvent.click(form.getByRole("button", { name: "Test and save" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && c.path === "/settings/grading")).toBe(true));
    const put = calls.find((c) => c.method === "PUT" && c.path === "/settings/grading")!;
    expect(put.body).toMatchObject({ provider: "openai", base_url: "", model: "gpt-5-mini", api_key: "sk-proj-SECRET", mode: "right_away" });
  });

  it("on a Cloud server offers no free address and says what a key on a shared server means", async () => {
    serve({ "/settings/grading": CLOUD });
    wrap(<GradingInApp />);
    const form = await openSetup();
    const names = form.getAllByRole("button").map((b) => b.textContent);
    expect(names).toEqual(expect.arrayContaining(["Azure OpenAI", "Claude (Anthropic)", "Claude in Foundry", "OpenAI"]));
    expect(form.queryByRole("button", { name: "Other" })).toBeNull();
    fireEvent.click(form.getByRole("button", { name: "OpenAI" }));
    expect(form.getByText(/the server's operator could technically use it: set a budget at OpenAI as well/)).toBeTruthy();
  });

  it("keeps a connection the server does not offer, marked, and asks for another default", async () => {
    const other: GradingConnection = {
      id: "c1",
      provider: "openai_compatible",
      provider_label: "OpenAI-compatible",
      base_url: "https://models.example.org/v1",
      key_hint: "x7Pa",
      has_key: true,
      state: "working",
      offered: false,
      last_error: null,
      reason: "Not offered on this server: remove it or choose another provider.",
      tested_at: "2026-12-01T08:00:00Z",
      month_spent_usd: 0,
      is_default: true,
      models: [
        {
          id: "m1",
          model: "llama-4-70b",
          reported_model: null,
          price_in_per_mtok: 0.4,
          price_out_per_mtok: 0.8,
          per_answer_usd: 0.001,
          is_default: true,
          is_harder: false,
          connection_id: "c1",
          effort: null,
        },
      ],
    };
    const view: GradingSettings = {
      ...CLOUD,
      configured: true,
      provider: "openai_compatible",
      provider_label: "OpenAI-compatible",
      base_url: other.base_url,
      model: "llama-4-70b",
      monthly_limit_usd: 5,
      mode: "right_away",
      has_key: true,
      state: "working",
      month_spent_usd: 0,
      per_answer_usd: 0.001,
      default_model_id: "m1",
      harder_model_id: null,
      connections: [other],
      models: other.models,
      max_connections: 5,
      max_models: 10,
      not_working: 0,
      earlier_spent_usd: 0,
      default_not_offered: true,
    };
    serve({ "/settings/grading": view });
    wrap(<GradingInApp />);
    expect(await screen.findByText("Not offered here")).toBeTruthy();
    expect(screen.queryByText("Working")).toBeNull();
    expect(screen.getByText("Not offered on this server: remove it or choose another provider.")).toBeTruthy();
    expect(screen.getByText(/Your default model is on a connection this server does not offer/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "+ Add a model" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Change base URL or key" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("button", { name: "Remove connection…" })).toBeTruthy();
  });
});

describe("Cloud: joining and ChatGPT", () => {
  it("says up front that RecallSpring works with the learner's own AI", async () => {
    serve({ "POST /auth/invitation": { valid: true, cloud: true } });
    window.history.replaceState(null, "", "/join#inv=abcDEF123_-xyz");
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/join"]}>
          <Routes>
            <Route path="/join" element={<JoinPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/RecallSpring works with an AI: your own assistant \(Claude, ChatGPT, Codex …\)/)).toBeTruthy();
  });

  it("says Sign in with ChatGPT is not offered on a shared server", () => {
    const status: ChatGptStatus = {
      connected: false,
      registered: false,
      unreadable: false,
      email: null,
      name: null,
      scopes: [],
      plan_usage: false,
      signed_in_at: null,
      unavailable_reason: "not_offered",
    };
    wrap(<ChatGptSignIn status={status} />);
    expect(screen.getByText(/not offered on a shared server/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Sign in with ChatGPT" })).toBeNull();
  });
});
