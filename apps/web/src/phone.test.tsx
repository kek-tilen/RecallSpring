import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ON_COMPUTER_STORE, PHONE_QUERY, TOUCH_QUERY } from "./media";
import { DRAFT_DAYS, dropOldDrafts } from "./pages/Answer";
import { ReviewPage } from "./pages/Review";
import { ReviewRunPage } from "./pages/ReviewRun";
import type { ReviewRunItem, ReviewRunView, WaitingAnswers } from "./types";

// The phone (2026-11-29): Save stays in reach with More beside it, no assistant offered as if it worked, answers kept
// as drafts while offline, and page titles that do not appear late.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

/** A screen that matches these media queries only. */
function screenIs(...queries: string[]) {
  vi.stubGlobal("matchMedia", (media: string) => ({ matches: queries.includes(media), media, addEventListener() {}, removeEventListener() {} }));
}

const item = (position: number, term: string): ReviewRunItem => ({
  position,
  concept_id: `c${position + 1}`,
  term,
  question_id: `q${position + 1}`,
  question_type: "open",
  bloom_level: 2,
  prompt: `Question about ${term}`,
  options: null,
  answer: null,
});

function runOf(items: ReviewRunItem[]): ReviewRunView {
  const open = items.filter((i) => !i.answer).map((i) => i.position);
  return {
    id: "r1",
    course_id: "k1",
    course_title: "Cell Biology",
    started_at: "2026-11-29T07:20:00Z",
    last_active_at: "2026-11-29T07:32:00Z",
    expires_at: "2026-12-02T07:32:00Z",
    ended_at: null,
    end_reason: null,
    open: open.length > 0,
    total: items.length,
    answered: items.length - open.length,
    next_position: open[0] ?? null,
    items,
    without_question: [],
  };
}

const WAITING: WaitingAnswers = {
  total: 1,
  items: [{ attempt_id: "a1", question_id: "q1", course_id: "k1", course_title: "Cell Biology", quiz_id: null, prompt: "Why?", unsure: false, submitted_at: "2026-11-29T07:00:00Z", self_grade: null }],
};

function serve({ waiting = { items: [], total: 0 } as WaitingAnswers } = {}) {
  let items = [item(0, "Osmosis"), item(1, "Diffusion"), item(2, "Sodium-potassium pump")];
  const posted: Record<string, unknown>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost").pathname.replace("/api/v1", "");
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    if (path === "/reviews/runs" && init?.method === "POST") return json({ run: runOf(items), started: false });
    const answered = /^\/reviews\/runs\/r1\/items\/(\d+)\/answer$/.exec(path);
    if (answered) {
      posted.push(body);
      const at = Number(answered[1]);
      items = items.map((i) =>
        i.position === at
          ? {
              ...i,
              answer: {
                attempt_id: `a${at}`,
                kind: body.kind as "answer",
                answer_text: String(body.answer_text ?? ""),
                selected_option: null,
                correct_option: null,
                unsure: !!body.unsure,
                guessing: false,
                learner_note: null,
                status: "saved_awaiting_evaluation",
                submitted_at: "2026-11-29T07:33:00Z",
                photos: [],
                grade: null,
                grade_status: null,
                evaluator_kind: null,
                feedback: null,
                can_change: true,
              },
            }
          : i,
      );
      return json(runOf(items));
    }
    if (path === "/reviews/runs") return json({ items: [] });
    if (path === "/answers/waiting") return json(waiting);
    if (path === "/reviews/due")
      return json({
        items: [{ concept_id: "c1", course_id: "k1", term: "Osmosis", due_at: "2026-11-28T08:00:00Z", is_due: true, step: 1, evidence_count: 1, lapse_count: 0, last_review_at: "2026-11-22T08:00:00Z", due_reason: {} }],
        note: "",
      });
    if (path === "/courses") return json([{ id: "k1", title: "Cell Biology" }]);
    if (path === "/settings/assistants") return json({ items: [{ key: "codex", connected: true, tokens: 1, last_used_at: null }], in_use: "codex", chosen: "codex" });
    if (path === "/auth/session") return json({ user: { assistant: "codex" } });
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

describe("Review now on a phone", () => {
  it("puts More beside a full-width Save; More skips, or saves as unsure at once", async () => {
    screenIs(PHONE_QUERY);
    const posted = serve();
    show("/review/now/k1");
    expect(await screen.findByText("1 of 3")).toBeTruthy();
    // the choices that sit beside Save on a computer are behind More
    expect(screen.queryByRole("button", { name: "Unsure" })).toBeNull();
    expect(screen.queryByRole("button", { name: "+ Add a note for your assistant" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    const sheet = screen.getByRole("dialog", { name: "More choices for this answer" });
    expect(within(sheet).getByRole("button", { name: "Save, but I'm unsure" }).hasAttribute("disabled")).toBe(true); // nothing written yet
    fireEvent.click(within(sheet).getByRole("button", { name: "Skip for now" }));
    expect(await screen.findByText("2 of 3")).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/Your answer/), { target: { value: "Particles spread from high to low." } });
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    fireEvent.click(within(screen.getByRole("dialog", { name: "More choices for this answer" })).getByRole("button", { name: "Save, but I'm unsure" }));
    expect(await screen.findByText("3 of 3")).toBeTruthy();
    expect(posted[0]).toMatchObject({ kind: "answer", answer_text: "Particles spread from high to low.", unsure: true });
  });

  it("keeps the answer on the device while offline and saves it once back online", async () => {
    const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    const posted = serve();
    show("/review/now/k1");
    expect(await screen.findByText("1 of 3")).toBeTruthy();
    expect(screen.getByText(/You're offline\. Your answer is kept on this device/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/Your answer/), { target: { value: "Water follows the solutes." } });
    const save = screen.getByRole("button", { name: "Save when online" });
    expect(save.hasAttribute("disabled")).toBe(true);
    const draft = JSON.parse(localStorage.getItem("rs-answer-draft:q1") ?? "{}") as { text?: string; at?: number };
    expect(draft.text).toBe("Water follows the solutes.");
    expect(typeof draft.at).toBe("number");

    online.mockReturnValue(true);
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    expect(screen.getByText("Back online. Your draft is still here.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save and next" }));
    expect(await screen.findByText("2 of 3")).toBeTruthy();
    expect(posted).toHaveLength(1);
    expect(localStorage.getItem("rs-answer-draft:q1")).toBeNull();
  });
});

describe("Assistants on a touch screen: not yet", () => {
  it("keeps Review in… but says why nothing opens, and offers Review now here", async () => {
    screenIs(PHONE_QUERY, TOUCH_QUERY);
    serve({ waiting: WAITING });
    show("/review");
    const button = await screen.findByRole("button", { name: "Review Cell Biology in, not yet on phone" });
    fireEvent.click(button);
    const sheet = screen.getByRole("dialog", { name: "Review Cell Biology in…" });
    const codex = within(sheet).getByRole("button", { name: /Codex/ });
    expect(codex.hasAttribute("disabled")).toBe(true);
    expect(codex.textContent).toContain("Not yet on phone");
    expect(within(sheet).getByRole("link", { name: "Review now here" }).getAttribute("href")).toBe("/review/now/k1");
    // answers that wait for a grade: no Grade my answers in…, a plain line instead
    expect(await screen.findByText(/Grade them with Codex on your computer\./)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Grade my answers in/ })).toBeNull();
  });

  it("trusts a computer's operating system when the browser reports only a touch screen (2026-11-30)", async () => {
    screenIs(TOUCH_QUERY);
    Object.defineProperty(navigator, "userAgentData", { value: { platform: "Windows", mobile: false }, configurable: true });
    try {
      serve({ waiting: WAITING });
      show("/review");
      expect(await screen.findByRole("button", { name: "Review Cell Biology in" })).toBeTruthy();
      expect(screen.queryByRole("button", { name: /not yet on phone/ })).toBeNull();
    } finally {
      delete (navigator as Navigator & { userAgentData?: unknown }).userAgentData;
    }
  });

  it("lets the learner say they are on a computer, and remembers it in this browser", async () => {
    screenIs(PHONE_QUERY, TOUCH_QUERY);
    serve({ waiting: WAITING });
    show("/review");
    fireEvent.click(await screen.findByRole("button", { name: "Review Cell Biology in, not yet on phone" }));
    fireEvent.click(screen.getByRole("button", { name: "Show the assistants" }));
    const menu = await screen.findByRole("menu", { name: "Review Cell Biology in" });
    expect(within(menu).getByRole("menuitem", { name: /Codex/ })).toBeTruthy();
    expect(localStorage.getItem(ON_COMPUTER_STORE)).toBe("1");
  });
});

describe("Page titles while loading", () => {
  it("shows the title at once, so the page does not jump when the data arrives", () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
    show("/review");
    expect(screen.getByRole("heading", { level: 1, name: "Review" })).toBeTruthy();
    expect(screen.getByRole("status", { name: "Loading" })).toBeTruthy();
  });
});

describe("Drafts", () => {
  it("are dropped after a week without typing", () => {
    const now = Date.UTC(2026, 10, 29);
    const day = 86_400_000;
    localStorage.setItem("rs-answer-draft:old", JSON.stringify({ text: "x", key: "k", at: now - (DRAFT_DAYS + 1) * day }));
    localStorage.setItem("rs-answer-note:fresh", JSON.stringify({ text: "y", key: "k", at: now - day }));
    localStorage.setItem("rs-answer-draft:undated", JSON.stringify({ text: "z", key: "k" }));
    localStorage.setItem("rs-rail", "hidden");
    dropOldDrafts(now);
    expect(localStorage.getItem("rs-answer-draft:old")).toBeNull();
    expect(localStorage.getItem("rs-answer-note:fresh")).not.toBeNull();
    expect(localStorage.getItem("rs-answer-draft:undated")).not.toBeNull();
    expect(localStorage.getItem("rs-rail")).toBe("hidden");
  });
});
