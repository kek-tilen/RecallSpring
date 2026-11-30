import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GradingInApp } from "./components/GradingInApp";
import { WaitingForGrade } from "./components/WaitingForGrade";
import { ResultsPage } from "./pages/Results";
import type { AttemptRow, GradingSettings, WaitingAnswers } from "./types";

// Several models, Graded just now, newest grades first (mockup approved 2026-11-29).

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const LUNA = { id: "m1", model: "gpt-6-luna", reported_model: "gpt-6-luna-2026-09-22", price_in_per_mtok: 0.2, price_out_per_mtok: 0.75, per_answer_usd: 0.001, is_default: true };
const SOL = { id: "m2", model: "gpt-6-sol", reported_model: "gpt-6-sol-2026-09-22", price_in_per_mtok: 1.25, price_out_per_mtok: 10, per_answer_usd: 0.012, is_default: false };

const WORKING: GradingSettings = {
  configured: true,
  providers: ["azure_openai", "openai_compatible"],
  allow_private_urls: false,
  provider: "azure_openai",
  provider_label: "Azure OpenAI",
  base_url: "https://my-res.openai.azure.com/openai/v1",
  model: "gpt-6-luna",
  reported_model: "gpt-6-luna-2026-09-22",
  price_in_per_mtok: 0.2,
  price_out_per_mtok: 0.75,
  monthly_limit_usd: 5,
  mode: "when_asked",
  key_hint: "9fQ2",
  has_key: true,
  state: "working",
  last_error: null,
  reason: null,
  tested_at: "2026-11-29T08:19:00Z",
  month_spent_usd: 0.01,
  limit_reached: false,
  near_limit: false,
  per_answer_usd: 0.001,
  models: [LUNA, SOL],
  default_model_id: "m1",
  harder_model_id: null,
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

function row(id: string, extra: Partial<AttemptRow>): AttemptRow {
  return {
    attempt_id: id,
    course_id: "k1",
    question_id: `q-${id}`,
    concepts: [],
    feedback: null,
    question: `Question ${id}`,
    question_type: "open",
    bloom_level: 2,
    kind: "answer",
    captured_via: "app_ui",
    status: "saved_awaiting_evaluation",
    submitted_at: "2026-11-28T17:05:00Z",
    quiz_id: null,
    grade: null,
    assessment_status: null,
    graded_by: null,
    in_app: true,
    ...extra,
  };
}

const wait = (ids: string[], status = "saved_awaiting_evaluation"): WaitingAnswers => ({
  total: ids.length,
  items: ids.map((id) => ({
    attempt_id: id,
    question_id: `q-${id}`,
    course_id: "k1",
    course_title: "Cell Biology",
    quiz_id: null,
    prompt: `Question ${id}`,
    unsure: false,
    submitted_at: "2026-11-28T17:05:00Z",
    self_grade: null,
    in_app: true,
    status,
  })),
});

describe("Grade them with my key, then Graded just now", () => {
  it("watches the answers until they are graded and then shows each grade with its first line", async () => {
    let phase = 0;
    serve((path) => {
      if (path === "/answers/waiting") {
        if (phase === 0) return json(wait(["a1", "a2"]));
        if (phase === 1) {
          phase = 2;
          return json(wait(["a1"], "evaluating")); // a2 is graded already
        }
        return json(wait([]));
      }
      if (path === "/grading/grade") {
        phase = 1;
        return json({ queued: 2, skipped: 0 }, 202);
      }
      if (path === "/settings/grading") return json(WORKING);
      if (path === "/auth/session") return json({ user: { assistant: "codex" } });
      if (path === "/attempts")
        return json([
          row("a1", { grade: 2, assessment_status: "final", status: "evaluated", feedback: "Correct about the gradient. The pump is missing.", graded_at: "2026-11-29T08:21:27Z", grader: { kind: "ai", name: "Azure OpenAI", model: "gpt-6-luna-2026-09-22" } as AttemptRow["grader"] }),
          row("a2", { grade: 3, assessment_status: "final", status: "evaluated", feedback: "Clear and complete.", graded_at: "2026-11-29T08:21:20Z", grader: { kind: "ai", name: "Azure OpenAI", model: "gpt-6-luna-2026-09-22" } as AttemptRow["grader"] }),
        ]);
      return undefined;
    });
    wrap(<WaitingForGrade />);
    fireEvent.click(await screen.findByRole("button", { name: "Grade them with my key" }));
    expect(await screen.findByText(/Grading 2 answers with gpt-6-luna… 1 of 2 done\./)).toBeTruthy();
    const card = await screen.findByRole("region", { name: "Graded just now" }, { timeout: 8000 });
    expect(within(card).getByText("Correct about the gradient.")).toBeTruthy();
    expect(within(card).getByText("Question a2")).toBeTruthy();
    expect(within(card).getByText(/Graded with gpt-6-luna-2026-09-22 · AI study feedback, not an exam score/)).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("region", { name: "Graded just now" })).toBeNull();
    expect(localStorage.getItem("rs.justGraded")).toBeNull();
  }, 15000);
});

describe("Settings: several models", () => {
  it("lists the models, turns on the rule for harder questions and tests a new model first", async () => {
    const calls = serve((path, init) => {
      if (path === "/settings/grading/options") return json({ ...WORKING, harder_model_id: "m2" });
      if (path === "/settings/grading/models" && init?.method === "POST")
        return json({ code: "grading_price_missing", message: "The test worked (gpt-6-nano-2026-09-22). Enter its price per million tokens from your provider's price page.", details: {} }, 422);
      if (path === "/settings/grading") return json(WORKING);
      return undefined;
    });
    wrap(<GradingInApp />);
    const list = await screen.findByRole("list", { name: "Models" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getByText("Default")).toBeTruthy();
    expect(within(list).getByText(/in \$1\.25 · out \$10 · about 1 cent an answer/)).toBeTruthy();
    expect(screen.getByText("Azure OpenAI · my-res")).toBeTruthy();

    fireEvent.click(screen.getByRole("checkbox", { name: /Grade harder questions \(Analyze, Evaluate\) with/ }));
    await waitFor(() => expect(calls.some((c) => c.path === "/settings/grading/options")).toBe(true));
    expect(calls.find((c) => c.path === "/settings/grading/options")!.body).toEqual({ harder_model_id: "m2" });

    fireEvent.click(screen.getByRole("button", { name: "+ Add a deployment" }));
    const form = screen.getByRole("form", { name: "Add a model" });
    fireEvent.change(within(form).getByLabelText(/Deployment name or model/), { target: { value: "gpt-6-nano" } });
    fireEvent.click(within(form).getByRole("button", { name: "Test and add" }));
    const note = await within(form).findByText(/Enter its price per million tokens/);
    expect(note.className).toContain("warn");
    expect(calls.find((c) => c.path === "/settings/grading/models")!.body).toEqual({ model: "gpt-6-nano" });
    expect(within(form).getByLabelText("Input price per million tokens")).toBeTruthy();
  });
});

describe("Results › Answers: newest grades first", () => {
  it("opens the answer from a link, puts a grade given today under Today and offers another model", async () => {
    localStorage.setItem("rs.gradesSeen", JSON.stringify({ since: "2026-01-01T00:00:00Z", ids: [] }));
    const now = new Date();
    const today = new Date(now.getTime() - 60_000).toISOString();
    const calls = serve((path) => {
      if (path === "/results/answers")
        return json({
          items: [
            row("a2", { grade: 2, assessment_status: "final", status: "evaluated", graded_at: today, feedback: "Partly right." }),
            row("a3", { grade: 3, assessment_status: "final", status: "evaluated", graded_at: today, feedback: "Good." }),
            row("a1", { submitted_at: "2026-11-20T10:00:00Z" }),
          ],
          total: 3,
          offset: 0,
          limit: 20,
        });
      if (path === "/attempts/a2")
        return json({
          id: "a2",
          question_id: "q-a2",
          kind: "answer",
          answer_text: "Because of the gradient.",
          answer_mode: "closed_notes",
          captured_via: "app_ui",
          status: "evaluated",
          submitted_at: "2026-11-28T17:05:00Z",
          assessments: [
            { id: "s1", evaluator_kind: "ai", provider: "azure_openai", model: "gpt-6-luna-2026-09-22", status: "final", grade: 2, confidence: "medium", feedback: "Partly right.", evidence_refs: [], strengths: [], gaps: [], remediation: null, factuality_flags: [], created_at: today },
          ],
          effective_assessment_id: "s1",
          photos: [],
        });
      if (path === "/attempts/a2/grade-again") return json({});
      if (path === "/settings/grading") return json(WORKING);
      if (path === "/courses") return json([{ id: "k1", title: "Cell Biology" }]);
      return undefined;
    });
    wrap(
      <Routes>
        <Route path="/simulations" element={<ResultsPage />} />
      </Routes>,
      "/simulations?view=answers&open=a2",
    );
    const list = await screen.findByRole("list", { name: "Answers" });
    const [a2, a3] = within(list).getAllByRole("listitem");
    expect(within(a2!).getByText("Today")).toBeTruthy();
    expect(within(a2!).getByText(/answered .* · graded today/)).toBeTruthy();
    expect(within(a2!).getByRole("button", { expanded: true })).toBeTruthy();
    // opened, so no longer new; the other grade of today is
    expect(within(a2!).queryByText("New")).toBeNull();
    expect(within(a3!).getByText("New")).toBeTruthy();
    const again = await within(a2!).findByRole("button", { name: "Grade again with gpt-6-sol" });
    expect(within(a2!).queryByRole("button", { name: "Grade again with gpt-6-luna" })).toBeNull();
    fireEvent.click(again);
    await waitFor(() => expect(calls.some((c) => c.path === "/attempts/a2/grade-again")).toBe(true));
    expect(calls.find((c) => c.path === "/attempts/a2/grade-again")!.body).toEqual({ model_id: "m2" });
  });
});
