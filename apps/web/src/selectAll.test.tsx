import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { toggled } from "./components/QuizForm";
import { ClosedEditor, scoringLine } from "./components/SelectAll";
import type { QuizItemView } from "./types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const ITEM: QuizItemView = {
  position: 1,
  question_id: "q1",
  type: "multi",
  prompt: "Which options identify the operating system?",
  options: [
    { key: "A", text: "-sV" },
    { key: "B", text: "-O" },
    { key: "C", text: "-p-" },
    { key: "D", text: "-A" },
  ],
  points: 2,
  correct_options: ["B", "D"],
  count_display: null,
} as QuizItemView;

describe("Select all that apply (F2)", () => {
  it("ticks and unticks an option, keeping the keys sorted", () => {
    expect(toggled(["D"], "B")).toEqual(["B", "D"]);
    expect(toggled(["B", "D"], "B")).toEqual(["D"]);
  });

  it("explains a score with its rule and count display", () => {
    expect(
      scoringLine({
        kind: "select_all",
        rule: "penalty",
        count_display: "hidden",
        score: 0,
        correct_options: ["B", "D"],
        ticked: ["B", "C"],
        right: 1,
        wrong: 1,
      }),
    ).toBe("Wrong ticks subtract, count hidden: 1 right, 1 wrong of 2 → 0 %");
  });

  it("the editor warns when via points does not match the correct options, then saves", async () => {
    const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
      String(url).includes("/exam-style")
        ? json({ rule: "no_penalty", count_display: "points", set: true, suggestion: null })
        : json({ items: [] }),
    );
    const done = vi.fn();
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ClosedEditor quizId="quiz-1" courseId="course-1" item={ITEM} onDone={done} />
      </QueryClientProvider>,
    );
    await screen.findByRole("button", { name: "Course default (Via points)" });
    const correct = screen.getAllByRole("checkbox", { name: "Correct" });
    fireEvent.click(correct[0]!); // A is correct too: three correct options, still 2 points
    expect(screen.getByRole("alert").textContent).toContain("Via points needs 3 points");
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Shown" }));
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(done).toHaveBeenCalled());
    const put = fetch.mock.calls.find(([u]) => String(u).includes("/questions/q1"))!;
    expect(put[1]?.method).toBe("PUT");
    expect(JSON.parse(String(put[1]?.body))).toEqual({
      prompt: ITEM.prompt,
      options: ITEM.options,
      correct_options: ["A", "B", "D"],
      count_display: "shown",
      points: 2,
    });
  });

  it("the editor will not save every option as correct", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json({ rule: "no_penalty", count_display: "hidden", set: false, suggestion: null }));
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ClosedEditor quizId="quiz-1" courseId="course-1" item={ITEM} onDone={() => {}} />
      </QueryClientProvider>,
    );
    for (const box of screen.getAllByRole("checkbox", { name: "Correct" })) if (!(box as HTMLInputElement).checked) fireEvent.click(box);
    expect(screen.getByText("Not every option can be correct.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
