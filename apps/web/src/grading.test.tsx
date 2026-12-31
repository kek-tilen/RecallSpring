import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GradingInApp } from "./components/GradingInApp";
import { WaitingForGrade } from "./components/WaitingForGrade";
import { aboutCost } from "./grading";
import { TOUCH_QUERY, PHONE_QUERY } from "./media";
import { ReviewRunPage } from "./pages/ReviewRun";
import type { GradingSettings, ReviewRunItem, ReviewRunView, WaitingAnswers } from "./types";

// Grading in the app with the learner's own key (mockup approved 2026-11-29).

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const WORKING: GradingSettings = {
  configured: true,
  providers: ["azure_openai", "openai_compatible"],
  allow_private_urls: false,
  provider: "azure_openai",
  provider_label: "Azure OpenAI",
  base_url: "https://my-res.openai.azure.com/openai/v1",
  model: "recallspring-grading",
  reported_model: "gpt-5-mini-2025-08-07",
  price_in_per_mtok: 0.25,
  price_out_per_mtok: 2,
  monthly_limit_usd: 5,
  mode: "right_away",
  key_hint: "7c1e",
  has_key: true,
  state: "working",
  last_error: null,
  reason: null,
  tested_at: "2026-11-29T21:40:00Z",
  month_spent_usd: 0.42,
  limit_reached: false,
  near_limit: false,
  per_answer_usd: 0.021,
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

function wrap(node: ReactNode, path = "/") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

function screenIs(...queries: string[]) {
  vi.stubGlobal("matchMedia", (media: string) => ({ matches: queries.includes(media), media, addEventListener() {}, removeEventListener() {} }));
}

describe("Settings › Grading in the app", () => {
  it("tests the key before saving it, then shows the month's spending and a quiet price", async () => {
    let view: GradingSettings = { configured: false, providers: ["azure_openai", "openai_compatible"], allow_private_urls: false };
    const calls = serve((path, init) => {
      if (path === "/settings/grading" && init?.method === "PUT") {
        view = { ...WORKING, month_spent_usd: 0, per_answer_usd: 0.004 };
        return json(view);
      }
      if (path === "/settings/grading") return json(view);
      return undefined;
    });
    wrap(<GradingInApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Set up grading with your key" }));
    const form = screen.getByRole("form", { name: "Set up grading with your key" });
    expect(within(form).getByText(/the question with its level and expected points, your answer and whether your\s+notes were open, and the excerpts/)).toBeTruthy();
    const save = within(form).getByRole("button", { name: "Test and save" });
    expect(save.hasAttribute("disabled")).toBe(true);
    fireEvent.change(within(form).getByLabelText("Endpoint"), { target: { value: "https://my-res.openai.azure.com" } });
    fireEvent.change(within(form).getByLabelText("Deployment name"), { target: { value: "recallspring-grading" } });
    fireEvent.change(within(form).getByLabelText(/API key/), { target: { value: "azure-key-SECRET-7c1e" } });
    fireEvent.click(save);
    expect(await screen.findByText(/Key ending …7c1e/)).toBeTruthy();
    const put = calls.find((c) => c.method === "PUT")!;
    expect(put.body).toMatchObject({
      provider: "azure_openai",
      base_url: "https://my-res.openai.azure.com",
      model: "recallspring-grading",
      api_key: "azure-key-SECRET-7c1e",
      monthly_limit_usd: 5,
      mode: "when_asked", // nothing goes to a provider on every save unless the learner chose it
    });
    expect(put.body.price_in_per_mtok).toBeUndefined(); // filled in from the model after the test
    expect(screen.getByText("This month: $0.00 of $5.00")).toBeTruthy();
    expect(screen.getByText("Less than a cent an answer.")).toBeTruthy();
    expect(screen.getByText("Working")).toBeTruthy();
    expect(document.body.textContent).not.toContain("azure-key-SECRET");
  });

  it("asks for the price when the model has no list price", async () => {
    serve((path, init) => {
      if (path === "/settings/grading" && init?.method === "PUT")
        return json({ code: "grading_price_missing", message: "The test worked (llama-3). Enter its price per million tokens from your provider's price page.", details: { reported_model: "llama-3" } }, 422);
      if (path === "/settings/grading") return json({ configured: false, providers: ["azure_openai", "openai_compatible"], allow_private_urls: false });
      return undefined;
    });
    wrap(<GradingInApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Set up grading with your key" }));
    fireEvent.click(screen.getByRole("button", { name: "Other" }));
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "https://api.example.com/v1" } });
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "llama-3" } });
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: "k" } });
    fireEvent.click(screen.getByRole("button", { name: "Test and save" }));
    const note = await screen.findByText(/Enter its price per million tokens/);
    expect(note.className).toContain("warn"); // a note, not an error: the key works
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByLabelText("Input price per million tokens")).toBeTruthy();
  });

  it("changes when answers are graded, and says when the key stopped working", async () => {
    const calls = serve((path, _init, body) => {
      if (path === "/settings/grading/options") return json({ ...WORKING, mode: body.mode });
      if (path === "/settings/grading") return json({ ...WORKING, state: "not_working", last_error: "ai_key_rejected", reason: "The provider did not accept your key. Your answer is saved and waits." });
      return undefined;
    });
    wrap(<GradingInApp />);
    expect(await screen.findByText("Not working")).toBeTruthy();
    expect(screen.getByText(/did not accept your key/)).toBeTruthy();
    expect((screen.getByRole("radio", { name: "Grade them right away with my key" }) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole("radio", { name: "Grade them with my key when I ask" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/grading/options")).toBe(true));
    expect(calls.find((c) => c.path === "/settings/grading/options")!.body).toEqual({ mode: "when_asked" });
  });
});

const WAITING: WaitingAnswers = {
  total: 3,
  items: [
    { attempt_id: "a1", question_id: "q1", course_id: "k1", course_title: "Cell Biology", quiz_id: null, prompt: "Why?", unsure: false, submitted_at: "2026-11-29T07:00:00Z", self_grade: null, in_app: true, status: "saved_awaiting_evaluation" },
    { attempt_id: "a2", question_id: "q2", course_id: "k1", course_title: "Cell Biology", quiz_id: null, prompt: "How?", unsure: false, submitted_at: "2026-11-29T07:01:00Z", self_grade: null, in_app: true, status: "saved_awaiting_evaluation" },
    { attempt_id: "a3", question_id: "q3", course_id: "k1", course_title: "Cell Biology", quiz_id: null, prompt: "Draw it", unsure: false, submitted_at: "2026-11-29T07:02:00Z", self_grade: null, in_app: false, status: "saved_awaiting_evaluation" },
  ],
};

describe("Answers that wait, with a key", () => {
  it("grades the ones typed in RecallSpring with the key, with the price as a small note", async () => {
    screenIs(PHONE_QUERY, TOUCH_QUERY);
    const calls = serve((path) => {
      if (path === "/answers/waiting") return json(WAITING);
      if (path === "/settings/grading") return json({ ...WORKING, mode: "when_asked" });
      if (path === "/grading/grade") return json({ queued: 2, skipped: 0 }, 202);
      if (path === "/settings/assistants") return json({ items: [], in_use: "codex", chosen: "codex" });
      if (path === "/auth/session") return json({ user: { assistant: "codex" } });
      return undefined;
    });
    wrap(<WaitingForGrade />);
    const button = await screen.findByRole("button", { name: "Grade 2 answers with my key" });
    expect(screen.getByText("about 4 cents")).toBeTruthy();
    expect(screen.getByText(/1 answer waits for your assistant/)).toBeTruthy();
    expect(screen.queryByText(/on your computer/)).toBeNull();
    fireEvent.click(button);
    await waitFor(() => expect(calls.some((c) => c.path === "/grading/grade")).toBe(true));
    expect(calls.find((c) => c.path === "/grading/grade")!.body).toEqual({ attempt_ids: ["a1", "a2"] });
  });

  it("offers nothing with the key when the answers are left for the assistant", async () => {
    screenIs(PHONE_QUERY, TOUCH_QUERY);
    serve((path) => {
      if (path === "/answers/waiting") return json(WAITING);
      if (path === "/settings/grading") return json({ ...WORKING, mode: "assistant" });
      if (path === "/auth/session") return json({ user: { assistant: "codex" } });
      return undefined;
    });
    wrap(<WaitingForGrade />);
    expect(await screen.findByText(/on your computer/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /with my key/ })).toBeNull();
  });
});

function item(position: number, term: string, answer: Partial<NonNullable<ReviewRunItem["answer"]>> | null): ReviewRunItem {
  return {
    position,
    concept_id: `c${position}`,
    term,
    question_id: `q${position}`,
    question_type: "open",
    bloom_level: 2,
    prompt: `Question about ${term}`,
    options: null,
    answer: answer && {
      attempt_id: `a${position}`,
      kind: "answer",
      answer_text: "My answer",
      selected_option: null,
      correct_option: null,
      unsure: false,
      guessing: false,
      learner_note: null,
      status: "saved_awaiting_evaluation",
      submitted_at: "2026-11-29T07:33:00Z",
      photos: [],
      grade: null,
      grade_status: null,
      evaluator_kind: null,
      feedback: null,
      can_change: false,
      ...answer,
    },
  };
}

describe("Review now, graded as you go", () => {
  it("shows the grades that arrived and the ones still being graded, and who graded them", async () => {
    const run: ReviewRunView = {
      id: "r1",
      course_id: "k1",
      course_title: "Cell Biology",
      started_at: "2026-11-29T07:20:00Z",
      last_active_at: "2026-11-29T07:32:00Z",
      expires_at: null,
      ended_at: "2026-11-29T07:40:00Z",
      end_reason: "finished",
      open: false,
      total: 2,
      answered: 2,
      next_position: null,
      items: [
        item(0, "Osmosis", { status: "evaluated", grade: 2, grade_status: "final", evaluator_kind: "ai", provider: "azure_openai", model: "gpt-5-mini", feedback: "Missing the solute side." }),
        item(1, "Diffusion", { status: "evaluating" }),
      ],
      without_question: [],
    };
    serve((path, init) => {
      if (path === "/reviews/runs" && init?.method === "POST") return json({ run, started: false });
      if (path === "/settings/grading") return json(WORKING);
      if (path === "/answers/waiting") return json({ items: [], total: 0 });
      if (path === "/courses") return json([{ id: "k1", title: "Cell Biology" }]);
      return undefined;
    });
    wrap(
      <Routes>
        <Route path="/review/now/:courseId" element={<ReviewRunPage />} />
      </Routes>,
      "/review/now/k1",
    );
    expect(await screen.findByText(/2 answers saved\. 1 being graded with your key/)).toBeTruthy();
    expect(screen.getByText("Grading…")).toBeTruthy();
    expect(screen.getByText("Feedback from Azure OpenAI · gpt-5-mini · AI study feedback, not an exam score")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Question 2: Diffusion, being graded" }).className).toContain("grading");
    expect(screen.getByRole("button", { name: "Question 1: Osmosis, graded" }).className).toContain("graded");
  });
});

describe("The price line", () => {
  it("stays small", () => {
    expect(aboutCost(0.002)).toBe("less than a cent");
    expect(aboutCost(0.012)).toBe("about 1 cent");
    expect(aboutCost(0.2)).toBe("about 20 cents");
    expect(aboutCost(1.5)).toBe("about $1.50");
  });
});
