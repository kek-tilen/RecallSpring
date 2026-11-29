import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GradingInApp } from "./components/GradingInApp";
import { feedbackFrom, GRADING_REASONS } from "./grading";
import type { GradingSettings } from "./types";

// Grading with Claude: Anthropic's own key or Claude in Microsoft Foundry (mockup approved 2026-11-29).

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const PROVIDERS = ["azure_openai", "openai_compatible", "anthropic_api", "foundry_anthropic"] as const;
const NOT_SET_UP: GradingSettings = { configured: false, providers: [...PROVIDERS], allow_private_urls: false };

const HAIKU = { id: "m1", model: "claude-haiku-5-5", reported_model: "claude-haiku-5-5", price_in_per_mtok: 0.1, price_out_per_mtok: 0.5, per_answer_usd: 0.0005, is_default: true, effort: "low" as const };
const SONNET = { id: "m2", model: "claude-sonnet-5-5", reported_model: "claude-sonnet-5-5", price_in_per_mtok: 2, price_out_per_mtok: 10, per_answer_usd: 0.01, is_default: false, effort: "low" as const };

const CLAUDE: GradingSettings = {
  ...NOT_SET_UP,
  configured: true,
  provider: "anthropic_api",
  provider_label: "Claude (Anthropic)",
  base_url: "https://api.anthropic.com",
  model: "claude-haiku-5-5",
  price_in_per_mtok: 0.1,
  price_out_per_mtok: 0.5,
  monthly_limit_usd: 5,
  mode: "when_asked",
  key_hint: "4Lk8",
  has_key: true,
  state: "working",
  month_spent_usd: 0.03,
  per_answer_usd: 0.0005,
  models: [HAIKU, SONNET],
  default_model_id: "m1",
  harder_model_id: null,
};

function serve(handler: (path: string, init: RequestInit | undefined, body: Record<string, unknown>) => Response | undefined) {
  const calls: { path: string; method: string; body: Record<string, unknown> }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    calls.push({ path, method: init?.method ?? "GET", body });
    return handler(path, init, body) ?? json({ items: [] });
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

describe("Setting up Claude", () => {
  it("asks only for the model and the key for Anthropic, and never sends an address", async () => {
    const calls = serve((path, init) => {
      if (path === "/settings/grading" && init?.method === "PUT") return json(CLAUDE);
      if (path === "/settings/grading") return json(NOT_SET_UP);
      return undefined;
    });
    wrap(<GradingInApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Set up grading with your key" }));
    fireEvent.click(screen.getByRole("button", { name: "Claude (Anthropic)" }));
    expect(screen.queryByLabelText("Base URL")).toBeNull();
    expect(screen.queryByLabelText("Endpoint")).toBeNull();
    expect(screen.getByText(/least expensive/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/^Model/), { target: { value: "claude-haiku-5-5" } });
    const submit = screen.getByRole("button", { name: "Test and save" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true); // the key is required
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: "sk-ant-SECRET-4Lk8" } });
    fireEvent.click(submit);
    await screen.findByText("Working");
    const put = calls.find((c) => c.method === "PUT")!;
    expect(put.body).toMatchObject({ provider: "anthropic_api", base_url: "", model: "claude-haiku-5-5", api_key: "sk-ant-SECRET-4Lk8" });
    expect(screen.getByText("Claude (Anthropic)")).toBeTruthy(); // no endpoint after the name
    expect(screen.getByRole("button", { name: "Change key" })).toBeTruthy();
    expect(document.body.textContent).not.toContain("SECRET");
  });

  it("asks Foundry for the Target URI and says how it is billed", async () => {
    serve((path) => (path === "/settings/grading" ? json(NOT_SET_UP) : undefined));
    wrap(<GradingInApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Set up grading with your key" }));
    fireEvent.click(screen.getByRole("button", { name: "Claude in Foundry" }));
    expect(screen.getByLabelText(/Target URI/)).toBeTruthy();
    expect(screen.getByLabelText("Deployment name")).toBeTruthy();
    expect(screen.getByLabelText(/^Key/)).toBeTruthy();
    expect(screen.getByText(/billed through the Azure Marketplace/)).toBeTruthy();
  });
});

describe("Claude models", () => {
  it("shows the thinking of each model and changes it in Edit", async () => {
    const calls = serve((path, _init, body) => {
      if (path === "/settings/grading/models/m2") return json({ ...CLAUDE, models: [HAIKU, { ...SONNET, effort: body.effort }] });
      if (path === "/settings/grading") return json(CLAUDE);
      return undefined;
    });
    wrap(<GradingInApp />);
    expect((await screen.findAllByText(/thinking Low/)).length).toBe(2);
    fireEvent.click(screen.getByRole("button", { name: "Edit claude-sonnet-5-5" }));
    const group = screen.getByRole("group", { name: "Thinking" });
    expect(group.querySelector("[aria-pressed=true]")?.textContent).toBe("Low");
    fireEvent.click(screen.getByRole("button", { name: "High" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText(/thinking High/)).toBeTruthy());
    expect(calls.find((c) => c.method === "PATCH")!.body).toMatchObject({ effort: "high", make_default: false });
  });

  it("does not offer thinking for models of other providers", async () => {
    const azure = { ...HAIKU, model: "gpt-6-luna", effort: null };
    serve((path) => (path === "/settings/grading" ? json({ ...CLAUDE, provider: "azure_openai", provider_label: "Azure OpenAI", models: [azure] }) : undefined));
    wrap(<GradingInApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit gpt-6-luna" }));
    expect(screen.queryByRole("group", { name: "Thinking" })).toBeNull();
    expect(screen.queryByText(/thinking/)).toBeNull();
  });
});

describe("Claude's words", () => {
  it("names Claude in the feedback line and explains a declined answer", () => {
    expect(feedbackFrom({ evaluator_kind: "ai", provider: "foundry_anthropic", model: "claude-haiku-5-5" })).toBe("Feedback from Claude · claude-haiku-5-5");
    expect(GRADING_REASONS.ai_declined).toMatch(/^Claude declined to grade this answer\. Your answer is saved/);
  });
});
