import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { gradeMessage } from "./components/StudyIn";
import { ReviewPage } from "./pages/Review";
import { ReviewRunPage } from "./pages/ReviewRun";
import type { OpenReviewRun, ReviewRunAnswer, ReviewRunItem, ReviewRunView, WaitingAnswers } from "./types";

// Review now and Grade my answers in… (UI direction, 2026-11-27): due concepts are answered here from memory, then
// the saved answers go to an assistant in one go. 2026-11-28: the review is kept, so you can leave and continue, look
// back at saved answers, change one while it waits for a grade, and leave a note for your assistant.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const WAITING: WaitingAnswers = {
  total: 2,
  items: [
    { attempt_id: "a1", question_id: "q1", course_id: "k1", course_title: "Cell Biology", quiz_id: null, prompt: "Why?", unsure: true, submitted_at: "2026-11-27T08:00:00Z", self_grade: null, answer: "Because\n  water moves." },
    { attempt_id: "a2", question_id: "q2", course_id: "k1", course_title: "Cell Biology", quiz_id: null, prompt: "How?", unsure: false, submitted_at: "2026-11-27T08:01:00Z", self_grade: null },
  ],
};

function item(position: number, term: string, extra: Partial<ReviewRunItem> = {}): ReviewRunItem {
  return {
    position,
    concept_id: `c${position + 1}`,
    term,
    question_id: `q${position + 1}`,
    question_type: "open",
    bloom_level: 2,
    prompt: `Question about ${term}`,
    options: null,
    answer: null,
    ...extra,
  };
}

function answerOf(n: number, fields: Partial<ReviewRunAnswer> = {}): ReviewRunAnswer {
  return {
    attempt_id: `a${n}`,
    kind: "answer",
    answer_text: "",
    selected_option: null,
    correct_option: null,
    unsure: false,
    guessing: false,
    learner_note: null,
    status: "saved_awaiting_evaluation",
    submitted_at: "2026-11-28T13:32:00Z",
    photos: [],
    grade: null,
    grade_status: null,
    evaluator_kind: null,
    feedback: null,
    can_change: true,
    ...fields,
  };
}

function runOf(items: ReviewRunItem[]): ReviewRunView {
  const open = items.filter((i) => !i.answer).map((i) => i.position);
  return {
    id: "r1",
    course_id: "k1",
    course_title: "Cell Biology",
    started_at: "2026-11-28T13:20:00Z",
    last_active_at: "2026-11-28T13:32:00Z",
    expires_at: "2026-12-01T13:32:00Z",
    ended_at: open.length ? null : "2026-11-28T13:40:00Z",
    end_reason: open.length ? null : "finished",
    open: open.length > 0,
    total: items.length,
    answered: items.length - open.length,
    next_position: open[0] ?? null,
    items,
    without_question: [{ concept_id: "c9", term: "Exocytosis" }],
  };
}

const THREE = () => [item(0, "Osmosis"), item(1, "Sodium-potassium pump"), item(2, "Diffusion")];

/** A tiny server that keeps one review run, like the API does. */
function serve({ items = THREE(), open = [] as OpenReviewRun[], waiting = { items: [], total: 0 } as WaitingAnswers, start = null as unknown } = {}) {
  const posted: { path: string; body: Record<string, unknown> }[] = [];
  const state = { items };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    if (init?.method === "POST") {
      // like the API: an Idempotency-Key that is not a UUID is refused
      const key = (init.headers as Record<string, string>)["Idempotency-Key"] ?? "";
      if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(key))
        return json({ code: "invalid_idempotency_key", message: "Idempotency-Key must be a UUID." }, 422);
      posted.push({ path, body });
    }
    if (path === "/reviews/runs" && init?.method === "POST") return json(start ?? { run: runOf(state.items), started: false });
    const answered = /^\/reviews\/runs\/r1\/items\/(\d+)\/answer$/.exec(path);
    if (answered) {
      const at = Number(answered[1]);
      const it = state.items[at]!;
      const mcq = it.question_type === "mcq";
      const a = answerOf(posted.length, {
        kind: body.kind as "answer" | "dont_know",
        answer_text: mcq ? `${String(body.option)}) …` : String(body.answer_text ?? ""),
        learner_note: (body.learner_note as string | null) ?? null,
        unsure: !!body.unsure,
        selected_option: mcq ? String(body.option) : null,
        correct_option: mcq ? "B" : null,
        ...(mcq || body.kind === "dont_know"
          ? { status: "evaluated", grade: body.option === "B" ? 2 : 0, grade_status: "final", evaluator_kind: "deterministic", feedback: body.option === "B" ? "Correct: B) Mitochondria." : "The correct answer is B) Mitochondria.", can_change: false }
          : {}),
      });
      state.items = state.items.map((i) => (i.position === at ? { ...i, answer: a } : i));
      return json(runOf(state.items));
    }
    if (path === "/reviews/runs/r1/end") return json({ ...runOf(state.items), open: false, end_reason: "ended" });
    if (path === "/reviews/runs") return json({ items: open });
    if (path === "/answers/waiting") return json(waiting);
    if (path === "/reviews/due")
      return json({ items: [{ concept_id: "c1", course_id: "k1", term: "Osmosis", due_at: "2026-11-25T08:00:00Z", is_due: true, step: 1, evidence_count: 1, lapse_count: 0, last_review_at: "2026-11-22T08:00:00Z", due_reason: {} }], note: "" });
    if (path === "/courses") return json([{ id: "k1", title: "Cell Biology" }]);
    if (path === "/settings/assistants") return json({ items: [{ key: "codex", connected: true, tokens: 0, last_used_at: null }], in_use: null, chosen: null });
    if (path === "/auth/session") return json({ user: { assistant: null } });
    return json({ items: [] });
  });
  return posted;
}

function show(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/review" element={<ReviewPage />} />
          <Route path="/review/now/:courseId" element={<ReviewRunPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const dot = (n: number) => screen.getByRole("button", { name: new RegExp(`^Question ${n}:`) });

describe("Review cards (2026-12-05)", () => {
  it("puts the most overdue course first and makes only its Review now primary", async () => {
    const due = (concept: string, course: string, at: string) => ({ concept_id: concept, course_id: course, term: concept, due_at: at, is_due: true, step: 1, evidence_count: 1, lapse_count: 0, last_review_at: null, due_reason: {} });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
      if (path === "/reviews/due") return json({ items: [due("c1", "k1", "2026-11-30T08:00:00Z"), due("c2", "k2", "2026-11-20T08:00:00Z"), due("c3", "k2", "2026-11-21T08:00:00Z")], note: "" });
      if (path === "/courses") return json([{ id: "k1", title: "Cell Biology", color: "green" }, { id: "k2", title: "Linear Algebra", color: "blue" }]);
      if (path === "/reviews/runs") return json({ items: [] });
      if (path === "/answers/waiting") return json({ items: [], total: 0 });
      if (path === "/settings/assistants") return json({ items: [], in_use: null, chosen: null });
      if (path === "/auth/session") return json({ user: { assistant: null } });
      return json({ items: [] });
    });
    show("/review");
    await screen.findByText("Linear Algebra");
    const links = await screen.findAllByRole("link", { name: "Review now" });
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/review/now/k2", "/review/now/k1"]);
    expect(links.map((l) => l.className.includes("primary"))).toEqual([true, false]);
  });
});

describe("Review now (2026-11-27)", () => {
  it("offers Review now beside Review in… per course, and the answers waiting for a grade", async () => {
    serve({ waiting: WAITING });
    show("/review");
    const now = await screen.findByRole("link", { name: "Review now" });
    expect(now.getAttribute("href")).toBe("/review/now/k1");
    expect(screen.getByRole("button", { name: "Review Cell Biology in" }).className).not.toContain("primary");
    const waiting = await screen.findByRole("region", { name: "2 answers waiting for a grade" });
    expect(within(waiting).getByRole("button", { name: "Grade my answers in" }).textContent).toBe("Grade my answers in…");
    // 2026-12-04: what was sent can be read before it is graded
    fireEvent.click(within(waiting).getByRole("button", { name: "See answers" }));
    const list = within(waiting).getByRole("list");
    expect(within(list).getByText("Why?")).toBeTruthy();
    expect(within(list).getByText((_, el) => el?.textContent === "Because\n  water moves." && el.tagName === "DIV")).toBeTruthy();
    expect(within(list).getByText("Unsure")).toBeTruthy();
    expect(within(list).getAllByRole("link", { name: "Open in Results" })[0]!.getAttribute("href")).toBe("/simulations?view=answers&grade=waiting&open=a1");
    fireEvent.click(within(waiting).getByRole("button", { name: "Hide answers" }));
    expect(within(waiting).queryByRole("list")).toBeNull();
  });

  it("offers Continue review where you left off", async () => {
    serve({
      open: [{ id: "r1", course_id: "k1", started_at: "2026-11-28T13:20:00Z", last_active_at: "2026-11-28T13:32:00Z", total: 12, answered: 5, next_position: 5, states: [] }],
    });
    show("/review");
    const go = await screen.findByRole("link", { name: "Continue review · 6 of 12" });
    expect(go.getAttribute("href")).toBe("/review/now/k1");
    expect(screen.getByText(/5 of 12 answered/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Review now" })).toBeNull();
  });

  it("saves with Ctrl+Enter, keeps a note for the assistant, and moves on", async () => {
    const posted = serve();
    show("/review/now/k1");
    expect(await screen.findByText("1 of 3")).toBeTruthy();
    const box = screen.getByLabelText(/Your answer/);
    fireEvent.focus(box);
    fireEvent.change(box, { target: { value: "Water moves to the side with more solutes." } });
    // the key is said quietly: on the button's tooltip, and faintly in the box while typing
    expect(screen.getByRole("button", { name: "Save and next" }).getAttribute("title")).toMatch(/Ctrl \+ Enter|⌘ \+ Enter/);
    expect(screen.getByText(/\+ Enter to save$/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "+ Add a note for your assistant" }));
    fireEvent.change(screen.getByLabelText(/Note for your assistant/), { target: { value: "Only covered in the lab." } });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });

    expect(await screen.findByText("2 of 3")).toBeTruthy();
    const sent = posted.find((p) => p.path === "/reviews/runs/r1/items/0/answer")!.body;
    expect(sent).toMatchObject({ kind: "answer", answer_text: "Water moves to the side with more solutes.", learner_note: "Only covered in the lab.", replace: false });
    expect(dot(1).getAttribute("aria-label")).toBe("Question 1: Osmosis, saved");
    expect(dot(2).getAttribute("aria-current")).toBe("step");
  });

  it("goes back to a saved answer, shows it read-only, and changes it while it waits for a grade", async () => {
    const items = THREE();
    items[0] = { ...items[0]!, answer: answerOf(1, { answer_text: "The cell shrinks.", learner_note: "Not sure." }) };
    const posted = serve({ items });
    show("/review/now/k1");
    // coming back continues at the first question without an answer
    expect(await screen.findByText("2 of 3")).toBeTruthy();
    fireEvent.click(dot(1));
    expect(await screen.findByText("The cell shrinks.")).toBeTruthy();
    expect(screen.getByText(/waiting for a grade/)).toBeTruthy();
    expect(screen.getByText("Note for your assistant: Not sure.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Go to the next open one · 2" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Change answer" }));
    const box = screen.getByLabelText(/Your answer/) as HTMLTextAreaElement;
    expect(box.value).toBe("The cell shrinks.");
    fireEvent.change(box, { target: { value: "The cell shrinks: water leaves it." } });
    fireEvent.click(screen.getByRole("button", { name: "Save the new answer" }));
    expect(await screen.findByText("2 of 3")).toBeTruthy();
    const sent = posted.find((p) => p.path === "/reviews/runs/r1/items/0/answer")!.body;
    expect(sent).toMatchObject({ replace: true, answer_text: "The cell shrinks: water leaves it.", learner_note: "Not sure." });
  });

  it("asks a concept with only a multiple-choice question that way and shows the check at once", async () => {
    const items = [item(0, "Krebs cycle", { question_type: "mcq", options: [{ key: "A", text: "Cytoplasm" }, { key: "B", text: "Mitochondria" }] }), item(1, "Osmosis")];
    const posted = serve({ items });
    show("/review/now/k1");
    expect(await screen.findByText(/Krebs cycle · choose one/)).toBeTruthy();
    const form = screen.getByRole("button", { name: "Check my answer" }).closest("form")!;
    fireEvent.keyDown(form, { key: "2" });
    expect((screen.getByRole("radio", { name: "B) Mitochondria" }) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Check my answer" }));
    expect(await screen.findByText("Correct: B) Mitochondria.")).toBeTruthy();
    expect(posted.find((p) => p.path.endsWith("/items/0/answer"))!.body).toMatchObject({ option: "B", guessing: false });
    // a checked choice stays on screen until you move on
    expect(screen.getByText("1 of 2 · 1 saved")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Go to the next open one · 2" }));
    expect(await screen.findByText("2 of 2")).toBeTruthy();
  });

  it("asks before ending with questions left, and they stay due", async () => {
    const posted = serve();
    show("/review/now/k1");
    fireEvent.click(await screen.findByRole("button", { name: "End review" }));
    const ask = screen.getByRole("group", { name: "End the review" });
    expect(within(ask).getByText("3 questions are not answered. They stay due.")).toBeTruthy();
    fireEvent.click(within(ask).getByRole("button", { name: "End review" }));
    await vi.waitFor(() => expect(posted.some((p) => p.path === "/reviews/runs/r1/end")).toBe(true));
  });

  it("sums up at the end and offers grading in one go", async () => {
    const items = THREE().slice(0, 2);
    serve({ items });
    show("/review/now/k1");
    fireEvent.change(await screen.findByLabelText(/Your answer/), { target: { value: "Fake mail." } });
    fireEvent.click(screen.getByRole("button", { name: "Unsure" }));
    fireEvent.click(screen.getByRole("button", { name: "Save and next" }));
    expect(await screen.findByText("2 of 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "I don't know" }));

    expect(await screen.findByRole("heading", { name: "Review done" })).toBeTruthy();
    expect(screen.getByText(/1 answer saved\. Each is waiting for a grade/)).toBeTruthy();
    expect(screen.getByText("Saved · unsure")).toBeTruthy();
    expect(screen.getByText("I don't know")).toBeTruthy();
    // a concept without a saved question goes to the assistant instead
    expect(screen.getByText(/Exocytosis has no saved question/)).toBeTruthy();
  });

  it("says everything is answered without a concept count that would not match the answers", async () => {
    serve({
      waiting: WAITING,
      start: { run: null, started: false, without_question: [], waiting: [{ concept_id: "c1", term: "Osmosis" }, { concept_id: "c2", term: "Diffusion" }, { concept_id: "c3", term: "Pump" }] },
    });
    show("/review/now/k1");
    expect(await screen.findByText(/Everything due in Cell Biology is answered and waits for a grade/)).toBeTruthy();
    expect(screen.queryByText(/3 concepts/)).toBeNull();
    expect(await screen.findByRole("region", { name: "2 answers waiting for a grade" })).toBeTruthy();
  });

  it("grades all at once by default, and one course at a time when they come from several", async () => {
    const two: WaitingAnswers = {
      total: 3,
      items: [
        ...WAITING.items,
        { attempt_id: "a3", question_id: "q3", course_id: "k2", course_title: "Organic Chemistry", quiz_id: null, prompt: "What?", unsure: false, submitted_at: "2026-11-27T09:00:00Z", self_grade: null },
      ],
    };
    serve({ waiting: two });
    show("/review");
    const waiting = await screen.findByRole("region", { name: "3 answers waiting for a grade" });
    expect(within(waiting).getByRole("button", { name: "Grade my answers in" })).toBeTruthy();
    expect(within(waiting).getByText("Or one course at a time")).toBeTruthy();
    expect(within(waiting).getByRole("button", { name: "Grade Cell Biology in" })).toBeTruthy();
    expect(within(waiting).getByRole("button", { name: "Grade Organic Chemistry in" })).toBeTruthy();
    // only that course's answers go into its message
    const one = gradeMessage({ items: two.items.slice(2), total: 1 }, "Organic Chemistry");
    expect(one).toMatch(/^Please grade my Organic Chemistry answers in RecallSpring: 1 saved answer waits for a grade\./);
    expect(one).toContain("attempt_id a3");
    expect(one).not.toContain("attempt_id a1");
  });

  it("offers no per-course choice when all answers are from one course", async () => {
    serve({ waiting: WAITING });
    show("/review");
    const waiting = await screen.findByRole("region", { name: "2 answers waiting for a grade" });
    expect(within(waiting).queryByText("Or one course at a time")).toBeNull();
  });

  it("writes one grading message with the waiting answers", () => {
    const text = gradeMessage(WAITING);
    expect(text).toMatch(/^Please grade my answers in RecallSpring: 2 saved answers wait for a grade\./);
    expect(text).toContain("- Cell Biology: question_id q1, attempt_id a1 (marked unsure)");
    expect(text).toContain("- Cell Biology: question_id q2, attempt_id a2");
    expect(gradeMessage({ ...WAITING, total: 30 })).toContain("…and 28 more (get_answers_to_grade lists them all).");
  });
});
