import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SimulationPage } from "./pages/Simulations";
import type { QuizItemView, QuizView } from "./types";

// Simulation views (mockup `simulation-views`, 2026-11-29): all questions open, or One at a time.

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const open = (n: number, earned: number | null, grade: number | null, points = 4): QuizItemView => ({
  position: n,
  question_id: `q${n}`,
  type: "open",
  prompt: `Explain topic ${n}.`,
  options: null,
  points,
  earned,
  answer: `My answer ${n}`,
  kind: "answer",
  grade,
  feedback: grade === null ? null : `Feedback ${n}`,
  graded_by: "assistant",
});

const QUIZ: QuizView = {
  quiz_id: "s1",
  course_id: "k1",
  title: "Midterm practice",
  status: "submitted",
  mode: "practice",
  created_at: "2026-11-29T20:00:00Z",
  submitted_at: "2026-11-29T21:05:00Z",
  earned_points: 7,
  max_points: 12,
  pending_items: 1,
  items: [open(1, 4, 4), open(2, 3, 2), open(3, null, null)],
  note: "",
};

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.search}</span>;
}

function show(path = "/simulations/s1") {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = typeof input === "string" ? input : (input as Request).url;
    if (url.includes("/quizzes/s1")) return json(QUIZ);
    if (url.includes("/auth/session")) return json({ user: { assistant: "codex" } });
    if (url.includes("/settings/assistants")) return json({ items: [], in_use: "codex", chosen: "codex" });
    return json([]);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/simulations/:quizId"
            element={
              <>
                <SimulationPage />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Simulation views", () => {
  it("shows every question open by default", async () => {
    show();
    const toggle = (await screen.findByRole("switch", { name: "One at a time" })) as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    expect(screen.getByText("My answer 1")).toBeTruthy();
    expect(screen.getByText("My answer 2")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Questions" })).toBeNull();
  });

  it("One at a time: rows, the first question without full points open, Previous and Next", async () => {
    show();
    fireEvent.click(await screen.findByRole("switch", { name: "One at a time" }));
    const list = screen.getByRole("list", { name: "Questions" });
    const rows = within(list).getAllByRole("button", { expanded: false }).concat(within(list).getAllByRole("button", { expanded: true }));
    expect(rows).toHaveLength(3);
    // question 1 has full points, so question 2 opens
    expect(within(list).getByRole("button", { expanded: true }).textContent).toContain("Explain topic 2.");
    expect(screen.getByText("My answer 2")).toBeTruthy();
    expect(screen.queryByText("My answer 1")).toBeNull();
    expect(screen.getByText("2 of 3")).toBeTruthy();
    expect(within(list).getByText("Waiting")).toBeTruthy(); // question 3 is not graded yet

    fireEvent.click(screen.getByRole("button", { name: "Next ›" }));
    await waitFor(() => expect(screen.getByText("My answer 3")).toBeTruthy());
    expect(screen.getByTestId("where").textContent).toBe("?q=3");
    expect((screen.getByRole("button", { name: "Next ›" }) as HTMLButtonElement).disabled).toBe(true);
    await waitFor(() => expect(document.activeElement?.id).toBe("sim-q-3"));

    fireEvent.click(screen.getByRole("button", { name: "‹ Previous" }));
    fireEvent.click(screen.getByRole("button", { name: "‹ Previous" }));
    await waitFor(() => expect(screen.getByText("My answer 1")).toBeTruthy());
    expect((screen.getByRole("button", { name: "‹ Previous" }) as HTMLButtonElement).disabled).toBe(true);

    // a tap on the open row closes it
    fireEvent.click(within(list).getByRole("button", { expanded: true }));
    expect(within(list).queryByRole("button", { expanded: true })).toBeNull();
    expect(screen.getByTestId("where").textContent).toBe("?q=0");
  });

  it("remembers the switch in this browser and opens the question in the address", async () => {
    localStorage.setItem("rs.simOneAtATime", "1");
    show("/simulations/s1?q=1");
    const toggle = (await screen.findByRole("switch", { name: "One at a time" })) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(screen.getByText("My answer 1")).toBeTruthy();
    expect(screen.getByText("1 of 3")).toBeTruthy();
    fireEvent.click(toggle);
    expect(localStorage.getItem("rs.simOneAtATime")).toBeNull();
    expect(screen.getByText("My answer 2")).toBeTruthy();
    expect(screen.getByText("My answer 1")).toBeTruthy();
  });

  it("moves only through the questions the filter shows", async () => {
    localStorage.setItem("rs.simOneAtATime", "1");
    show();
    fireEvent.click(await screen.findByRole("checkbox", { name: "Show only questions without full points" }));
    const list = screen.getByRole("list", { name: "Questions" });
    expect(within(list).queryByText("Explain topic 1.")).toBeNull();
    expect(screen.getByText("1 of 2")).toBeTruthy();
  });
});

// Answering one at a time (mockup `simulation-answering`, 2026-11-29): rows marked with how each question is answered.

const mcq = (n: number) => ({
  position: n,
  question_id: `a${n}`,
  type: "mcq",
  prompt: `Which port ${n}?`,
  options: [
    { key: "A", text: `Port ${n}1` },
    { key: "B", text: `Port ${n}2` },
  ],
  points: 1,
  earned: null,
  answer: null,
  grade: null,
});
const openQ = (n: number) => ({ ...mcq(n), type: "open", prompt: `Explain service ${n}.`, options: null, points: 2 });

const OPEN_QUIZ = {
  quiz_id: "s2",
  course_id: "k1",
  title: "Ports practice",
  status: "open",
  mode: "practice",
  created_at: "2026-11-29T13:39:00Z",
  submitted_at: null,
  opened_at: "2026-11-29T13:40:00Z",
  draft: {
    a1: { option: "A" },
    a2: { option: "B", guessing: true },
    a3: { dont_know: true },
    a4: { text: "Cleartext passwords.", unsure: true },
  },
  draft_saved_at: "2026-11-29T13:45:00Z",
  items: [mcq(1), mcq(2), mcq(3), openQ(4), mcq(5), openQ(6)],
  note: "",
} as unknown as QuizView;

function showForm(path = "/simulations/s2") {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = typeof input === "string" ? input : (input as Request).url;
    if (url.includes("/quizzes/s2/draft")) return json({ saved_at: "2026-11-29T13:50:00Z" });
    if (url.includes("/quizzes/s2")) return json(OPEN_QUIZ);
    if (url.includes("/auth/session")) return json({ user: { assistant: "codex" } });
    if (url.includes("/settings/assistants")) return json({ items: [], in_use: "codex", chosen: "codex" });
    return json([]);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/simulations/:quizId"
            element={
              <>
                <SimulationPage />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const rowOf = (list: HTMLElement, n: number) =>
  within(list)
    .getAllByRole("button")
    .find((b) => b.classList.contains("sim-row") && b.textContent?.startsWith(`${n}.`))!;

describe("Answering one at a time", () => {
  it("keeps the whole form by default", async () => {
    showForm();
    const toggle = (await screen.findByRole("switch", { name: "One at a time" })) as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    expect(screen.queryByRole("list", { name: "Questions" })).toBeNull();
    expect(document.getElementById("q-a1")?.textContent).toBe("1. Which port 1?");
    expect(document.getElementById("q-a6")?.textContent).toBe("6. Explain service 6.");
    expect(screen.queryByRole("checkbox", { name: "Show only questions without an answer" })).toBeNull();
  });

  it("marks each row, opens the first question without an answer, moves with Previous and Next", async () => {
    showForm();
    fireEvent.click(await screen.findByRole("switch", { name: "One at a time" }));
    expect(localStorage.getItem("rs.simOneAtATime")).toBe("1");
    const list = screen.getByRole("list", { name: "Questions" });
    expect(rowOf(list, 1).textContent).toContain("Answered");
    expect(rowOf(list, 2).textContent).toContain("Guess");
    expect(rowOf(list, 3).textContent).toContain("I don't know");
    expect(rowOf(list, 4).textContent).toContain("Unsure");
    expect(rowOf(list, 5).textContent).toContain("Not answered");
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("?q=5"));
    expect(rowOf(list, 5).getAttribute("aria-expanded")).toBe("true");
    expect(within(list).getByText("5 of 6")).toBeTruthy();

    // answering changes the mark at once
    fireEvent.click(screen.getByLabelText(/Port 52/));
    expect(rowOf(list, 5).textContent).toContain("Answered");

    fireEvent.click(screen.getByRole("button", { name: "Next ›" }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("?q=6"));
    await waitFor(() => expect(document.activeElement?.id).toBe("q-a6"));
    expect((screen.getByRole("button", { name: "Next ›" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Next question" }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Previous question" }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("?q=5"));
  });

  it("filter: only questions without an answer; the one you answer stays until you move on", async () => {
    localStorage.setItem("rs.simOneAtATime", "1");
    showForm();
    const filter = await screen.findByRole("checkbox", { name: "Show only questions without an answer" });
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("?q=5"));
    fireEvent.click(filter);
    const list = screen.getByRole("list", { name: "Questions" });
    await waitFor(() => expect(within(list).getByText("1 of 2")).toBeTruthy());
    expect(within(list).queryByText("Which port 1?")).toBeNull();

    fireEvent.click(screen.getByLabelText(/Port 51/));
    expect(rowOf(list, 5).textContent).toContain("Answered");
    fireEvent.click(screen.getByRole("button", { name: "Next ›" }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("?q=6"));
    expect(within(list).queryByText("Which port 5?")).toBeNull();
    expect(within(list).getByText("1 of 1")).toBeTruthy();
  });
});
