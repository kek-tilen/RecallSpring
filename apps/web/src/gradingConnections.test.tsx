import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { GradeWithKey } from "./components/GradeWithKey";
import { GradingInApp } from "./components/GradingInApp";
import type { AssessmentDetail, AttemptRow, GradingConnection, GradingModel, GradingSettings } from "./types";

// Several grading connections (mockup approved 2026-11-29).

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

const model = (id: string, name: string, conn: string, extra: Partial<GradingModel> = {}): GradingModel => ({
  id,
  model: name,
  reported_model: name,
  price_in_per_mtok: 0.2,
  price_out_per_mtok: 0.75,
  per_answer_usd: 0.001,
  is_default: false,
  is_harder: false,
  connection_id: conn,
  effort: null,
  ...extra,
});

const LUNA = model("m1", "gpt-6-luna", "c1", { is_default: true });
const SONNET = model("m2", "claude-sonnet-5-5", "c2", { per_answer_usd: 0.012, effort: "medium", is_harder: true });

const AZURE: GradingConnection = {
  id: "c1",
  provider: "azure_openai",
  provider_label: "Azure OpenAI",
  base_url: "https://my-res.openai.azure.com/openai/v1",
  key_hint: "9fQ2",
  has_key: true,
  state: "not_working",
  last_error: "ai_key_rejected",
  reason: "The provider did not accept your key. Your answer is saved and waits.",
  tested_at: "2026-11-29T08:19:00Z",
  month_spent_usd: 0.12,
  is_default: true,
  models: [LUNA],
};
const FOUNDRY: GradingConnection = {
  id: "c2",
  provider: "foundry_anthropic",
  provider_label: "Claude in Microsoft Foundry",
  base_url: "https://my-foundry.services.ai.azure.com/anthropic",
  key_hint: "4Lk8",
  has_key: true,
  state: "working",
  last_error: null,
  reason: null,
  tested_at: "2026-11-29T21:40:00Z",
  month_spent_usd: 0.27,
  is_default: false,
  models: [SONNET],
};

const TWO: GradingSettings = {
  configured: true,
  providers: ["azure_openai", "openai_compatible", "anthropic_api", "foundry_anthropic"],
  allow_private_urls: false,
  provider: "azure_openai",
  provider_label: "Azure OpenAI",
  base_url: AZURE.base_url,
  model: "gpt-6-luna",
  monthly_limit_usd: 5,
  mode: "right_away",
  key_hint: "9fQ2",
  has_key: true,
  state: "not_working",
  month_spent_usd: 0.39,
  limit_reached: false,
  near_limit: false,
  per_answer_usd: 0.001,
  default_model_id: "m1",
  harder_model_id: "m2",
  connections: [AZURE, FOUNDRY],
  models: [LUNA, SONNET],
  max_connections: 5,
  max_models: 10,
  not_working: 1,
  earlier_spent_usd: 0,
};

type Handler = (path: string, init: RequestInit | undefined, body: Record<string, unknown>) => Response | undefined;

function serve(handler: Handler) {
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

describe("Settings: several connections", () => {
  it("shows one card per connection, marks only the one that does not work and says so for the default", async () => {
    serve((path) => (path === "/settings/grading" ? json(TWO) : undefined));
    wrap(<GradingInApp />);
    expect(await screen.findByText("1 not working")).toBeTruthy();
    expect(screen.getByText(/Your default model's connection \(Azure OpenAI · my-res\) is not working/)).toBeTruthy();
    const azure = within(screen.getByRole("list", { name: "Azure OpenAI · my-res models" }));
    expect(azure.getByText("Default")).toBeTruthy();
    const foundry = within(screen.getByRole("list", { name: "Claude in Microsoft Foundry · my-foundry models" }));
    expect(foundry.getByText("Harder questions")).toBeTruthy();
    expect(foundry.getByText(/thinking Medium/)).toBeTruthy();
    expect(screen.getByText(/did not accept your key/)).toBeTruthy();
    expect(screen.getAllByText("Not working")).toHaveLength(1);
    expect(screen.getAllByText("Working")).toHaveLength(1);
    expect(screen.getByText("Azure OpenAI $0.12 · Claude in Microsoft Foundry $0.27")).toBeTruthy();
    expect(screen.getByText("2 of 5 · 2 of 10 models")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "+ Add a deployment" })).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Remove all keys…" })).toBeTruthy();
  });

  it("adds a connection without a limit field, tested first", async () => {
    const calls = serve((path, init) => {
      if (path === "/settings/grading/connections" && init?.method === "POST") return json(TWO);
      if (path === "/settings/grading") return json(TWO);
      return undefined;
    });
    wrap(<GradingInApp />);
    fireEvent.click(await screen.findByRole("button", { name: "+ Add a connection" }));
    const form = screen.getByRole("form", { name: "Add a connection" });
    expect(within(form).queryByLabelText(/Monthly limit/)).toBeNull();
    expect(within(form).getByText(/Counts towards your monthly limit of \$5\.00, together with your other connections/)).toBeTruthy();
    fireEvent.click(within(form).getByRole("button", { name: "Other" }));
    fireEvent.change(within(form).getByLabelText("Base URL"), { target: { value: "https://openrouter.ai/api/v1" } });
    fireEvent.change(within(form).getByLabelText("Model"), { target: { value: "mistralai/mistral-small" } });
    fireEvent.change(within(form).getByLabelText(/API key/), { target: { value: "sk-or-SECRET-x7Pa" } });
    fireEvent.click(within(form).getByRole("button", { name: "Test and save" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/grading/connections")).toBe(true));
    const post = calls.find((c) => c.path === "/settings/grading/connections")!;
    expect(post.body).toEqual({
      provider: "openai_compatible",
      base_url: "https://openrouter.ai/api/v1",
      model: "mistralai/mistral-small",
      api_key: "sk-or-SECRET-x7Pa",
    });
    await waitFor(() => expect(screen.queryByRole("form", { name: "Add a connection" })).toBeNull());
  });

  it("changes a connection's key through its own address, and the default from any connection", async () => {
    const calls = serve((path, init) => {
      if (path === "/settings/grading/connections/c1" && init?.method === "PUT") return json(TWO);
      if (path === "/settings/grading/models/m2") return json(TWO);
      if (path === "/settings/grading") return json(TWO);
      return undefined;
    });
    wrap(<GradingInApp />);
    fireEvent.change(await screen.findByRole("combobox", { name: "Default model" }), { target: { value: "m2" } });
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/grading/models/m2")).toBe(true));
    expect(calls.find((c) => c.path === "/settings/grading/models/m2")!.body).toEqual({ make_default: true });

    fireEvent.click(screen.getAllByRole("button", { name: "Change endpoint or key" })[0]!);
    const form = screen.getByRole("form", { name: "Change Azure OpenAI · my-res" });
    expect(within(form).queryByLabelText(/Monthly limit/)).toBeNull();
    expect((within(form).getByLabelText("Endpoint") as HTMLInputElement).value).toBe("https://my-res.openai.azure.com");
    fireEvent.change(within(form).getByLabelText(/API key/), { target: { value: "azure-NEW-key-1a2b" } });
    fireEvent.click(within(form).getByRole("button", { name: "Test and save" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/grading/connections/c1")).toBe(true));
    expect(calls.find((c) => c.path === "/settings/grading/connections/c1")!.body).toMatchObject({
      provider: "azure_openai",
      base_url: "https://my-res.openai.azure.com",
      model: "gpt-6-luna",
      api_key: "azure-NEW-key-1a2b",
    });
  });

  it("removes a connection after asking, and says the rule for harder questions turns off", async () => {
    const calls = serve((path) => {
      if (path === "/settings/grading/connections/c2/remove") return json({ ...TWO, connections: [AZURE], models: [LUNA] });
      if (path === "/settings/grading") return json(TWO);
      return undefined;
    });
    wrap(<GradingInApp />);
    const buttons = await screen.findAllByRole("button", { name: "Remove connection…" });
    fireEvent.click(buttons[1]!);
    const dialog = screen.getByRole("dialog", { name: "Remove Claude in Microsoft Foundry · my-foundry?" });
    expect(within(dialog).getByText(/its 1 model is removed\. Grades it gave stay\./)).toBeTruthy();
    expect(within(dialog).getByText("The rule for harder questions turns off.")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove connection" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/grading/connections/c2/remove")).toBe(true));
  });

  it("asks for another default before removing the default model's connection", async () => {
    const calls = serve((path) => {
      if (path === "/settings/grading/models/m2") return json(TWO);
      if (path === "/settings/grading/connections/c1/remove") return json({ ...TWO, connections: [FOUNDRY], models: [SONNET] });
      if (path === "/settings/grading") return json(TWO);
      return undefined;
    });
    wrap(<GradingInApp />);
    const buttons = await screen.findAllByRole("button", { name: "Remove connection…" });
    fireEvent.click(buttons[0]!);
    const dialog = screen.getByRole("dialog", { name: "Remove Azure OpenAI · my-res?" });
    expect((within(dialog).getByLabelText(/New default model/) as HTMLSelectElement).value).toBe("m2");
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove connection" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/grading/connections/c1/remove")).toBe(true));
    const order = calls.map((c) => c.path).filter((p) => p !== "/settings/grading");
    expect(order).toEqual(["/settings/grading/models/m2", "/settings/grading/connections/c1/remove"]);
  });
});

describe("Grade again with …, grouped by connection", () => {
  it("lists the models by connection and greys out the one that does not work", async () => {
    const calls = serve((path) => {
      if (path === "/settings/grading") return json({ ...TWO, harder_model_id: null });
      if (path === "/attempts/a1/grade-again") return json({});
      return undefined;
    });
    const row = { attempt_id: "a1", in_app: true } as unknown as AttemptRow;
    const current = { evaluator_kind: "assistant", model: null } as unknown as AssessmentDetail;
    wrap(<GradeWithKey row={row} current={current} />);
    const group = await screen.findByRole("group", { name: "Grade again with" });
    expect(within(group).getByText("Azure OpenAI · my-res")).toBeTruthy();
    expect(within(group).getByText("Claude in Microsoft Foundry · my-foundry")).toBeTruthy();
    const luna = within(group).getByRole("button", { name: "Grade again with gpt-6-luna" }) as HTMLButtonElement;
    expect(luna.disabled).toBe(true);
    expect(within(luna).getByText("Not working")).toBeTruthy();
    const sonnet = within(group).getByRole("button", { name: "Grade again with claude-sonnet-5-5" }) as HTMLButtonElement;
    expect(sonnet.disabled).toBe(false);
    fireEvent.click(sonnet);
    await waitFor(() => expect(calls.some((c) => c.path === "/attempts/a1/grade-again")).toBe(true));
    expect(calls.find((c) => c.path === "/attempts/a1/grade-again")!.body).toEqual({ model_id: "m2" });
  });
});
