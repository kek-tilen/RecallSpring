import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SimulationPage } from "./pages/Simulations";
import type { GradingSettings, QuizItemView, QuizView } from "./types";

// A simulation's open answers graded with the learner's own key (2026-12-04).

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const open = (n: number, extra: Partial<QuizItemView> = {}): QuizItemView => ({
  position: n,
  question_id: `q${n}`,
  attempt_id: `a${n}`,
  type: "open",
  prompt: `Explain topic ${n}.`,
  options: null,
  points: 4,
  earned: null,
  answer: `My answer ${n}`,
  kind: "answer",
  grade: null,
  status: "saved_awaiting_evaluation",
  in_app: true,
  evaluation_error: null,
  ...extra,
});

const quiz = (items: QuizItemView[]): QuizView => ({
  quiz_id: "s1",
  course_id: "k1",
  title: "XSD practice",
  status: "submitted",
  mode: "practice",
  created_at: "2026-11-29T20:00:00Z",
  submitted_at: "2026-11-29T21:05:00Z",
  earned_points: 0,
  max_points: 4 * items.length,
  pending_items: items.filter((i) => i.grade === null).length,
  items,
  note: "",
});

const grading = (mode: GradingSettings["mode"]) =>
  ({ configured: true, has_key: true, mode, state: "working", limit_reached: false, per_answer_usd: 0.004, model: "grader", providers: [], allow_private_urls: false }) as unknown as GradingSettings;

function show(q: QuizView, g: GradingSettings) {
  const posted: { path: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : (input as Request).url;
    const path = new URL(url, "http://localhost").pathname.replace("/api/v1", "");
    if (init?.method === "POST") {
      posted.push({ path, body: JSON.parse(String(init.body)) });
      return json({ queued: 2, skipped: 0, has_key: true }, 202);
    }
    if (path === "/quizzes/s1") return json(q);
    if (path === "/settings/grading") return json(g);
    if (path === "/auth/session") return json({ user: { assistant: "codex" } });
    if (path === "/settings/assistants") return json({ items: [], in_use: "codex", chosen: "codex" });
    return json([]);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/simulations/s1"]}>
        <Routes>
          <Route path="/simulations/:quizId" element={<SimulationPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return posted;
}

describe("Grading a simulation with my key", () => {
  it("grades the open answers typed in RecallSpring with one click, at a price", async () => {
    const posted = show(quiz([open(1), open(2), open(3, { in_app: false })]), grading("when_asked"));
    const button = await screen.findByRole("button", { name: "Grade 2 answers with my key" });
    expect(screen.getByRole("region", { name: "3 open answers wait for a grade" })).toBeTruthy();
    expect(screen.getByText("about 1 cent")).toBeTruthy();
    expect(screen.getByText(/1 answer waits for your assistant/)).toBeTruthy();
    fireEvent.click(button);
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toEqual({ path: "/grading/grade", body: { attempt_ids: ["a1", "a2"] } });
    expect(await screen.findByText(/Being graded with your key/)).toBeTruthy();
  });

  it("says why grading stopped and offers it again", async () => {
    show(quiz([open(1, { evaluation_error: "grading_limit_reached" })]), grading("when_asked"));
    expect(await screen.findByText(/Monthly limit reached/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Grade them with my key" })).toBeTruthy();
  });

  it("keeps the assistant's message when grading in the app is not set up", async () => {
    show(quiz([open(1)]), { configured: false, providers: [], allow_private_urls: false } as GradingSettings);
    expect(await screen.findByText(/1 open answer waiting for a grade/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /with my key/ })).toBeNull();
  });
});
