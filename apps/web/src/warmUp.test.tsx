import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WarmUpPage } from "./pages/WarmUp";
import type { ReviewRunAnswer, ReviewRunItem, ReviewRunView, SelfCheck } from "./types";

// Exam-day warm-up (2026-12-02): up to five short questions on the day of an exam; after each answer the key points
// from the material and the learner's own self-check (never a grade); a calm end without a "one more" offer.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function item(position: number, term: string, extra: Partial<ReviewRunItem> = {}): ReviewRunItem {
  return {
    position,
    concept_id: `c${position + 1}`,
    term,
    question_id: `q${position + 1}`,
    question_type: "open",
    bloom_level: 2,
    prompt: `What is ${term}?`,
    options: null,
    answer: null,
    self_check: null,
    papers: position === 0 ? { on: 3, of: 3 } : null,
    key_points: [],
    sources: [],
    ...extra,
  };
}

function answer(text: string): ReviewRunAnswer {
  return {
    attempt_id: "a1",
    kind: "answer",
    answer_text: text,
    selected_option: null,
    correct_option: null,
    unsure: false,
    guessing: false,
    learner_note: null,
    status: "saved_awaiting_evaluation",
    submitted_at: "2026-12-02T07:00:00Z",
    photos: [],
    grade: null,
    grade_status: null,
    evaluator_kind: null,
    feedback: null,
    can_change: true,
  };
}

function runOf(items: ReviewRunItem[], ended = false): ReviewRunView {
  const open = items.filter((i) => !i.answer).map((i) => i.position);
  const closed = ended || open.length === 0;
  return {
    id: "w1",
    kind: "warm_up",
    target_id: "t1",
    target_name: "1. kolokvij",
    course_id: "k1",
    course_title: "Forensics",
    started_at: "2026-12-02T06:50:00Z",
    last_active_at: "2026-12-02T07:00:00Z",
    expires_at: null,
    ended_at: closed ? "2026-12-02T07:10:00Z" : null,
    end_reason: closed ? (ended ? "ended" : "finished") : null,
    open: !closed,
    total: items.length,
    answered: items.length - open.length,
    next_position: closed ? null : (open[0] ?? null),
    items,
    without_question: [],
  };
}

function serve(start: ReviewRunView | null) {
  const posted: { path: string; body: Record<string, unknown> }[] = [];
  let run = start;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    if (init?.method === "POST") posted.push({ path, body });
    if (path === "/reviews/warm-up") return json({ run, started: !!run });
    const answered = /^\/reviews\/runs\/w1\/items\/(\d+)\/answer$/.exec(path);
    if (answered && run) {
      const at = Number(answered[1]);
      run = runOf(
        run.items.map((i) =>
          i.position === at
            ? { ...i, answer: answer(String(body.answer_text ?? "")), key_points: [`${i.term} first point`, `${i.term} second point`], sources: ["Lecture 2, slide 14"] }
            : i,
        ),
      );
      return json(run);
    }
    const checked = /^\/reviews\/runs\/w1\/items\/(\d+)\/self-check$/.exec(path);
    if (checked && run) {
      const at = Number(checked[1]);
      run = { ...run, items: run.items.map((i) => (i.position === at ? { ...i, self_check: body.self_check as SelfCheck } : i)) };
      return json(run);
    }
    if (path === "/reviews/runs/w1/end" && run) {
      run = runOf(run.items, true);
      return json(run);
    }
    if (path === "/auth/session") return json({ user: { assistant: null } });
    return json({ items: [] });
  });
  return posted;
}

function show() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/warm-up/t1"]}>
        <Routes>
          <Route path="/warm-up/:targetId" element={<WarmUpPage />} />
          <Route path="/" element={<p>Today page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function answerNow(text: string) {
  const box = screen.getByLabelText(/Your answer/);
  fireEvent.change(box, { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Save and check" }));
  return screen.findByRole("region", { name: "Key points from your material" });
}

describe("exam-day warm-up (2026-12-02)", () => {
  it("shows the key points after each answer, keeps the self-check apart from a grade, and ends calmly", async () => {
    const posted = serve(runOf([item(0, "Order of volatility"), item(1, "Hash value")]));
    show();
    expect(await screen.findByText("1 of 2")).toBeTruthy();
    expect(screen.getByText(/on 3 of 3 past papers/)).toBeTruthy();

    const points = await answerNow("Registers first, then memory.");
    expect(points.textContent).toContain("Order of volatility first point");
    expect(points.textContent).toContain("Lecture 2, slide 14");
    expect(screen.getByText(/not a grade/)).toBeTruthy();
    expect(posted.find((p) => p.path === "/reviews/warm-up")!.body).toEqual({ target_id: "t1" });
    expect(posted.find((p) => p.path === "/reviews/runs/w1/items/0/answer")!.body).toMatchObject({ kind: "answer", answer_text: "Registers first, then memory." });

    fireEvent.click(within(screen.getByRole("group", { name: "How did it go?" })).getByRole("button", { name: "Partly" }));
    expect(await screen.findByText("2 of 2")).toBeTruthy();
    expect(posted.find((p) => p.path === "/reviews/runs/w1/items/0/self-check")!.body).toEqual({ self_check: "partly" });

    await answerNow("A fingerprint of the data.");
    fireEvent.click(screen.getByRole("button", { name: "Got it" }));
    expect(await screen.findByRole("heading", { name: "Warmed up. Good luck." })).toBeTruthy();
    expect(screen.getByText("1 of 2 felt solid.")).toBeTruthy();
    expect(screen.getByText("Partly: Order of volatility.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /one more|harder/i })).toBeNull();
    expect(screen.getByRole("link", { name: "Back to Today" }).getAttribute("href")).toBe("/");
  });

  it("ends at any time without asking", async () => {
    const posted = serve(runOf([item(0, "Order of volatility"), item(1, "Hash value")]));
    show();
    fireEvent.click(await screen.findByRole("button", { name: /End warm-up/ }));
    expect(await screen.findByRole("heading", { name: "Good luck." })).toBeTruthy();
    expect(posted.some((p) => p.path === "/reviews/runs/w1/end")).toBe(true);
  });

  it("opens at an answer that still waits for its self-check", async () => {
    serve(runOf([item(0, "Order of volatility", { answer: answer("Registers."), key_points: ["Most volatile first"] }), item(1, "Hash value")]));
    show();
    expect(await screen.findByText("1 of 2")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Key points from your material" }).textContent).toContain("Most volatile first");
  });

  it("says when there is nothing to warm up with", async () => {
    serve(null);
    show();
    expect(await screen.findByText("Nothing to warm up with yet.")).toBeTruthy();
  });
});
