import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { improveMessage } from "./pages/Course";
import { ResultsPage, families } from "./pages/Results";
import type { AttemptRow, QuizSummary } from "./types";

// Results (UI direction, 2026-11-27): simulations with their versions side by side, and every answer with its grade.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const quiz = (id: string, extra: Partial<QuizSummary> = {}): QuizSummary => ({
  id,
  course_id: "k1",
  title: "Midterm 1 practice",
  mode: "practice",
  status: "submitted",
  items: 3,
  created_at: "2026-11-23T08:00:00Z",
  submitted_at: "2026-11-23T09:00:00Z",
  earned_points: 2,
  max_points: 4,
  pending_items: 0,
  version: 1,
  retake_of: null,
  ...extra,
});

const QUIZZES = [
  quiz("v2", { version: 2, retake_of: "v1", earned_points: 1, max_points: 2, created_at: "2026-11-23T10:00:00Z", same_day_practice: true }),
  quiz("v1"),
  quiz("lab", { title: "Lab quiz practice", created_at: "2026-11-16T08:00:00Z", earned_points: 3 }),
];

const row = (id: string, grade: number | null, extra: Partial<AttemptRow> = {}): AttemptRow => ({
  attempt_id: id,
  course_id: "k1",
  question_id: `q-${id}`,
  question: "Why does it stop speeding up?",
  question_type: "open",
  bloom_level: 3,
  kind: "answer",
  captured_via: "app_ui",
  status: grade === null ? "saved_awaiting_evaluation" : "evaluated",
  submitted_at: "2026-11-26T08:00:00Z",
  quiz_id: null,
  grade,
  assessment_status: grade === null ? null : "final",
  graded_by: grade === null ? null : "ai",
  concepts: [{ id: `c-${id}`, term: `Concept ${id}` }],
  feedback: grade === null ? null : "Saturation, correct. Name the carrier next time.",
  ...extra,
});

const page = (items: unknown[], extra: object = {}) => ({ items, total: items.length, offset: 0, limit: 10, ...extra });

const ANSWERS = [row("a", 3), row("b", 1, { course_id: "k2" }), row("c", null)];

const seen: Record<string, unknown>[] = []; // the bodies of the searches

function serve() {
  seen.length = 0;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost");
    const asked = JSON.parse((init?.body as string | undefined) ?? "{}") as { course_id?: string; grade?: string };
    if (url.pathname.includes("/results/")) seen.push(asked);
    const path = url.pathname.replace("/api/v1", "");
    if (path === "/results/simulations") return json(page(QUIZZES, { total: 2, matches: {} }));
    if (path === "/results/answers") {
      // the server filters (2026-11-30); this stand-in filters the same way
      const { course_id: course, grade } = asked;
      const rows = ANSWERS.filter(
        (a) => (!course || a.course_id === course) && (!grade || (grade === "waiting" ? a.grade === null : a.grade === Number(grade))),
      );
      return json(page(rows, { limit: 20 }));
    }
    if (path === "/quizzes/v1")
      return json({
        quiz_id: "v1",
        course_id: "k1",
        title: "Midterm 1 practice",
        status: "submitted",
        items: [],
        comparison: {
          benchmark_quiz_id: "v1",
          versions: [
            { version: 1, quiz_id: "v1", status: "submitted", scope: "first", submitted_at: null, earned_points: 2, max_points: 4, pending_items: 0, same_day_practice: false },
            { version: 2, quiz_id: "v2", status: "submitted", scope: "not_full", submitted_at: null, earned_points: 1, max_points: 2, pending_items: 0, same_day_practice: true },
          ],
          questions: [
            { position: 1, question_id: "qa", prompt: "Sodium-potassium pump", points: 2, versions: [{ version: 1, quiz_id: "v1", earned: 1, grade: 2, kind: "answer" }, { version: 2, quiz_id: "v2", earned: 2, grade: 3, kind: "answer" }] },
            { position: 2, question_id: "qb", prompt: "Membrane fluidity", points: 2, versions: [{ version: 1, quiz_id: "v1", earned: 2, grade: 3, kind: "answer" }, null] },
          ],
        },
      });
    if (path === "/attempts") return json(ANSWERS);
    if (path === "/courses")
      return json([
        { id: "k1", title: "Cell Biology", status: "active" },
        { id: "k2", title: "Linear Algebra", status: "archived" },
      ]);
    const one = path.match(/^\/attempts\/(\w+)$/);
    if (one) {
      const grade = one[1] === "a" ? 3 : 1;
      return json({
        id: one[1],
        question_id: `q-${one[1]}`,
        kind: "answer",
        answer_text: "It saturates.",
        answer_mode: "closed_book",
        captured_via: "app_ui",
        status: "evaluated",
        submitted_at: "2026-11-26T08:00:00Z",
        effective_assessment_id: "s1",
        assessments: [
          { id: "s1", grade, status: "final", confidence: "medium", evaluator_kind: "ai", feedback: "Name the carrier.", evidence_refs: [], strengths: [], gaps: [], remediation: null, factuality_flags: [], created_at: "2026-11-26T09:00:00Z" },
        ],
      });
    }
    return json({});
  });
}

function show(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/simulations" element={<ResultsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Results (2026-11-27)", () => {
  it("groups a simulation with its retakes, newest first", () => {
    const list = families(QUIZZES);
    expect(list.map((f) => [f.first.id, f.versions.map((v) => v.id)])).toEqual([
      ["v1", ["v1", "v2"]],
      ["lab", ["lab"]],
    ]);
  });

  it("lists simulations with their benchmark score and compares the versions per question", async () => {
    serve();
    show("/simulations");
    const list = await screen.findByRole("list", { name: "Simulations" });
    const first = within(list).getAllByRole("button")[0]!;
    expect(first.getAttribute("aria-pressed")).toBe("true");
    expect(first.textContent).toContain("Midterm 1 practice");
    expect(first.textContent).toContain("2 versions");
    expect(first.textContent).toContain("2/4");
    const detail = screen.getByRole("region", { name: "Midterm 1 practice" });
    const rows = await within(detail).findAllByRole("row");
    expect(rows[1]!.textContent).toContain("Sodium-potassium pump");
    // small chips as in the drawing ("Partial 2"), the full label as their name
    expect(rows[1]!.textContent).toContain("Partial 2");
    expect(within(rows[1]!).getByLabelText("Solid (3/4)").textContent).toBe("Solid 3");
    expect(rows[2]!.textContent).toContain("–");
    expect(detail.textContent).toContain("Version 2 has only the questions without full points; practice only, not counted in readiness.");
    expect(within(detail).getByRole("button", { name: "Retake without full points" })).toBeTruthy();
    expect(within(detail).getByRole("link", { name: "Open answers" }).getAttribute("href")).toBe("/simulations/v2");
  });

  it("puts Answer it next to the line saying the simulation is not submitted", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
      if (path === "/results/simulations")
        return json({ items: [quiz("o1", { status: "open", submitted_at: null, earned_points: null, title: "Ports practice" })], matches: {}, total: 1, offset: 0, limit: 10 });
      if (path === "/quizzes/o1") return json({ quiz_id: "o1", course_id: "k1", title: "Ports practice", status: "open", items: [], comparison: null });
      return json([]);
    });
    show("/simulations");
    const detail = await screen.findByRole("region", { name: "Ports practice" });
    const note = await within(detail).findByText(/Not submitted yet/);
    const answer = within(detail).getByRole("link", { name: "Answer it" });
    expect(answer.getAttribute("href")).toBe("/simulations/o1");
    expect(note.parentElement).toBe(answer.parentElement); // on the same line, not below the questions
    expect(within(detail).queryByRole("link", { name: "Open answers" })).toBeNull();
  });

  it("shows a simulation's questions in full before Answer it, without starting it (2026-12-04)", async () => {
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
      calls.push(`${init?.method ?? "GET"} ${path}`);
      if (path === "/results/simulations")
        return json({ items: [quiz("o1", { status: "open", submitted_at: null, earned_points: null, title: "XSD practice" })], matches: {}, total: 1, offset: 0, limit: 10 });
      if (path === "/quizzes/o1")
        return json({
          quiz_id: "o1",
          course_id: "k1",
          title: "XSD practice",
          status: "open",
          comparison: null,
          items: [
            { position: 1, question_id: "q1", type: "open", prompt: "Fix this declaration:\n\n```xml\n<xs:element name=\"year\"/>\n```", options: null, points: 3 },
            { position: 2, question_id: "q2", type: "mcq", prompt: "Which is a simple type?", options: [{ key: "A", text: "xs:string" }, { key: "B", text: "xs:sequence" }], points: 1 },
          ],
        });
      return json([]);
    });
    show("/simulations");
    const detail = await screen.findByRole("region", { name: "XSD practice" });
    const toggle = await within(detail).findByRole("button", { name: "Show the 2 questions" });
    expect(within(detail).queryByText("Which is a simple type?")).toBeNull();
    fireEvent.click(toggle);
    expect(within(detail).getByLabelText("xml code").textContent).toBe('<xs:element name="year"/>');
    expect(within(detail).getByText("Which is a simple type?")).toBeTruthy();
    expect(within(detail).getByText("A) xs:string")).toBeTruthy();
    expect(within(detail).getByText("open · 3 pts")).toBeTruthy();
    expect(within(detail).getByText("Reading the questions does not start the clock.")).toBeTruthy();
    expect(calls.some((c) => c.startsWith("POST /quizzes"))).toBe(false); // the form (and its clock) was never opened
  });

  it("lists every answer with its concept, feedback and grade, filtered by course and grade", async () => {
    serve();
    show("/simulations?view=answers");
    const list = await screen.findByRole("list", { name: "Answers" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(list.textContent).toContain("Concept a");
    expect(list.textContent).toContain("Saturation, correct.");
    expect(list.textContent).not.toContain("Name the carrier");
    expect(list.textContent).toContain("Waiting for a grade");

    // a course of a past semester is in the list, below the active ones
    expect(screen.getByRole("group", { name: "Past semesters" }).textContent).toContain("Linear Algebra");
    fireEvent.change(screen.getByLabelText("Course"), { target: { value: "k2" } });
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Answers" })).getAllByRole("listitem")).toHaveLength(1));
    expect(seen.at(-1)!.course_id).toBe("k2");
    fireEvent.change(screen.getByLabelText("Course"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Grade"), { target: { value: "waiting" } });
    await waitFor(() =>
      expect(within(screen.getByRole("list", { name: "Answers" })).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
        expect.stringContaining("Concept c"),
      ]),
    );
    expect(screen.getByText("1 of 1 match")).toBeTruthy();
    expect(screen.getByText("AI grades are study feedback, not a score.")).toBeTruthy();
  });

  it("shows the question of an opened answer, and Let's improve only for grades 0-2", async () => {
    serve();
    show("/simulations?view=answers");
    const list = await screen.findByRole("list", { name: "Answers" });
    const [good, weak] = within(list).getAllByRole("listitem");
    fireEvent.click(within(weak!).getByRole("button", { expanded: false }));
    expect(await within(weak!).findByText("Why does it stop speeding up?")).toBeTruthy();
    expect(within(weak!).getByText(/^Question · Bloom 3 · Apply/)).toBeTruthy();
    expect(await within(weak!).findByRole("button", { name: "Let's improve in" })).toBeTruthy();
    fireEvent.click(within(good!).getByRole("button", { expanded: false }));
    expect(await within(good!).findByText("Name the carrier.")).toBeTruthy();
    expect(within(good!).queryByRole("button", { name: "Let's improve in" })).toBeNull();
  });

  it("asks the assistant to explain the gaps, then one new question at the same level", () => {
    const message = improveMessage(row("b", 1), 1);
    expect(message).toContain("attempt_id b");
    expect(message).toContain("on Concept b");
    expect(message).toContain("what was missing in the feedback");
    expect(message).toContain("one new question on the same concept at the same level (Bloom 3, Apply), not the same question");
    expect(improveMessage(row("b", 0), 0)).toContain("first explain the concept briefly");
  });
});
