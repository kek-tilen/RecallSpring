import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { localDate } from "./format";
import { CourseFactsTab, FactsExamCard, FactsRoundPage } from "./pages/Facts";
import { ReviewPage } from "./pages/Review";
import type { Fact, FactOutcome, FactsSummary } from "./types";

// Facts (ADR-015, 2026-11-29): a round checks typed answers on the server; a miss comes back later in the round.

beforeAll(() => {
  Object.assign(HTMLDialogElement.prototype, {
    showModal(this: HTMLDialogElement) {
      this.setAttribute("open", "");
    },
    close(this: HTMLDialogElement) {
      // like a browser: closing fires "close", so a dialog that closes another one is caught here
      if (!this.hasAttribute("open")) return;
      this.removeAttribute("open");
      this.dispatchEvent(new Event("close"));
    },
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function inDays(n: number): string {
  const d = new Date();
  d.setDate(d.getDate() + n);
  return localDate(d);
}

const PACE = { per_day: 15, base_per_day: 15, boost_until: null, enough: true, suggested: null, until: null, exam: null };
const SUMMARY: FactsSummary = { course_id: "c1", total: 2, recalled: 0, learning: 1, new: 1, due: 1, new_today: 1, minutes: 1, pace: PACE };

function outcome(over: Partial<FactOutcome>): FactOutcome {
  return {
    answer_id: "a1",
    fact_id: "f1",
    mode: "typed",
    result: "right",
    written: "",
    answer: "22",
    accepted: [],
    decided: true,
    passed: true,
    counted: true,
    next_due_on: null,
    ...over,
  };
}

type Call = { method: string; path: string; body: Record<string, unknown> | null };

function serve(routes: (call: Call) => Response | undefined): Call[] {
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(typeof input === "string" ? input : (input as Request).url, "http://localhost");
    const call = {
      method: init?.method ?? "GET",
      path: url.pathname.replace("/api/v1", ""),
      body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null,
    };
    calls.push(call);
    const r = routes(call);
    if (r) return r;
    if (call.path === "/courses") return json([{ id: "c1", title: "Networks", color: "teal" }]);
    if (call.path === "/reviews/due") return json({ items: [], note: "" });
    return json({ items: [] });
  });
  return calls;
}

function show(path: string, element: React.ReactNode, route = path) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={route} element={element} />
          <Route path="*" element={<p>elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("a round of facts", () => {
  it("shows a new fact first, checks typed answers and asks a miss again later in the round", async () => {
    const round = {
      course_id: "c1",
      summary: SUMMARY,
      items: [
        { fact_id: "f1", prompt: "Which port does SSH use?", new: true, answer: "22", sources: ["Lecture 3 · p. 14"], numeric: true },
        { fact_id: "f2", prompt: "What does DNS stand for?", new: false, answer: null, sources: ["§ Names"], numeric: false },
      ],
    };
    let f2 = 0;
    let rounds = 0;
    const calls = serve(({ method, path }) => {
      // the server has nothing left once the round is answered: a refetch must not replace the summary
      if (path === "/courses/c1/facts/round") return json(rounds++ === 0 ? round : { ...round, items: [] });
      if (method === "POST" && path === "/facts/f1/answers")
        return json(outcome({ written: " 22", next_due_on: inDays(2) }), 201);
      if (method === "POST" && path === "/facts/f2/answers") {
        f2 += 1;
        return f2 === 1
          ? json(outcome({ answer_id: "a2", fact_id: "f2", result: "wrong", written: "dns", answer: "Domain Name System", passed: false }), 201)
          : json(outcome({ answer_id: "a3", fact_id: "f2", mode: "shown", result: null, answer: "Domain Name System", decided: false, passed: null, counted: false }), 201);
      }
      if (method === "POST" && path === "/facts/answers/a3/decision")
        return json(outcome({ answer_id: "a3", fact_id: "f2", mode: "shown", result: null, answer: "Domain Name System", counted: false }));
      return undefined;
    });
    show("/review/facts/c1", <FactsRoundPage />, "/review/facts/:courseId");

    // 1. new: read it once
    expect(await screen.findByText("Which port does SSH use?")).toBeTruthy();
    expect(screen.getByText("22")).toBeTruthy();
    expect(screen.getByText("Lecture 3 · p. 14")).toBeTruthy();
    expect(screen.getByText("1 of 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Got it" }));
    // 2. then from memory: the answer is no longer on the page
    const box = screen.getByRole("textbox", { name: "Which port does SSH use?" });
    expect(box.getAttribute("inputmode")).toBe("numeric");
    expect(screen.queryByText("22")).toBeNull();
    fireEvent.change(box, { target: { value: " 22" } });
    fireEvent.submit(box.closest("form")!);
    expect(await screen.findByText("Right.")).toBeTruthy();
    expect(screen.getByText("Next in 2 days.")).toBeTruthy();
    const sent = calls.find((c) => c.path === "/facts/f1/answers")!;
    expect(sent.body).toMatchObject({ mode: "typed", text: " 22" }); // saved exactly as typed
    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    // 3. a due fact is asked from memory; a miss shows the answer and what was written
    expect(await screen.findByText("What does DNS stand for?")).toBeTruthy();
    expect(screen.getByText("2 of 2")).toBeTruthy();
    const box2 = screen.getByRole("textbox", { name: "What does DNS stand for?" });
    fireEvent.change(box2, { target: { value: "dns" } });
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    expect(await screen.findByText(/Not this time:/)).toBeTruthy();
    expect(screen.getByText(/You wrote dns\./)).toBeTruthy();
    expect(screen.getByText("It comes back later in this round, until you get it once.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    // 4. again in the same round: Show answer, then the learner decides
    expect(await screen.findByText("Again")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show answer" }));
    expect(await screen.findByRole("button", { name: "Knew it" })).toBeTruthy();
    expect(calls.filter((c) => c.path === "/facts/f2/answers")[1]!.body).toMatchObject({ mode: "shown", text: "" });
    fireEvent.click(screen.getByRole("button", { name: "Knew it" }));
    expect(await screen.findByText("It already counted today; this try helps you remember it.")).toBeTruthy();
    expect(calls.find((c) => c.path === "/facts/answers/a3/decision")!.body).toEqual({ decision: "right" });
    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    // 5. round done
    expect(await screen.findByText(/2 facts in 1 minute/)).toBeTruthy();
    const stats = screen.getByText("first time").closest(".fact-stats")!;
    expect(stats.textContent).toBe("1first time1after another try0shown");
    expect(screen.getByText(/Next: 1 in 2 days\./)).toBeTruthy();
    expect(screen.getByText(/The new one is learning now\. A fact counts as recalled when you remember it on a later day\./)).toBeTruthy();
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText("Nothing to learn here today.")).toBeNull();
  });

  it("leaves a close answer to the learner", async () => {
    const round = {
      course_id: "c1",
      summary: SUMMARY,
      items: [{ fact_id: "f1", prompt: "What does SSH stand for?", new: false, answer: null, sources: [], numeric: false }],
    };
    const calls = serve(({ method, path }) => {
      if (path === "/courses/c1/facts/round") return json(round);
      if (method === "POST" && path === "/facts/f1/answers")
        return json(outcome({ result: "close", written: "Secure Shel", answer: "Secure Shell", decided: false, passed: null, counted: false }), 201);
      if (method === "POST" && path === "/facts/answers/a1/decision")
        return json(outcome({ result: "close", written: "Secure Shel", answer: "Secure Shell", next_due_on: inDays(1) }));
      return undefined;
    });
    show("/review/facts/c1", <FactsRoundPage />, "/review/facts/:courseId");
    const box = await screen.findByRole("textbox", { name: "What does SSH stand for?" });
    fireEvent.change(box, { target: { value: "Secure Shel" } });
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    expect(await screen.findByText(/Does it count\?/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Count as right" }));
    expect(await screen.findByText("Next tomorrow.")).toBeTruthy();
    expect(calls.find((c) => c.path.endsWith("/decision"))!.body).toEqual({ decision: "right" });
  });

  it("says so when there is nothing for today", async () => {
    serve(({ path }) => (path === "/courses/c1/facts/round" ? json({ course_id: "c1", summary: SUMMARY, items: [] }) : undefined));
    show("/review/facts/c1", <FactsRoundPage />, "/review/facts/:courseId");
    expect(await screen.findByText("Nothing to learn here today.")).toBeTruthy();
  });
});

describe("facts on Review", () => {
  it("adds a Facts line, also for a course with only facts for today", async () => {
    serve(({ path }) =>
      path === "/facts/due" ? json({ items: [{ course_id: "c1", due: 9, new_today: 3, minutes: 3 }] }) : undefined,
    );
    show("/review", <ReviewPage />);
    const line = (await screen.findByText("Learn facts")).closest(".review-facts")!;
    expect(line.textContent).toContain("Facts · 9 due · 3 new · ~3 min");
    expect(within(line as HTMLElement).getByRole("link", { name: "Learn facts" }).getAttribute("href")).toBe("/review/facts/c1");
    expect(screen.getByText("no concepts due")).toBeTruthy();
    expect(screen.getByText("12 facts for today")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Review now" })).toBeNull();
  });
});

function fact(over: Partial<Fact>): Fact {
  return {
    id: "f1",
    course_id: "c1",
    concept_id: null,
    group: "Ports",
    prompt: "Which port does SSH use?",
    answer: "22",
    accepted: [],
    pair_id: null,
    source_refs: [],
    sources: [],
    created_by: "assistant",
    state: "recalled",
    status: "recalled",
    due_on: inDays(5),
    due_reason: "fsrs",
    last_review_on: null,
    deleted_at: null,
    ...over,
  };
}

describe("the course's Facts tab", () => {
  it("lists facts by group, adds one both ways, and removes one with Restore", async () => {
    const items = [
      fact({ id: "f1", pair_id: "f2" }),
      fact({ id: "f2", prompt: "Which service uses port 22?", answer: "SSH", pair_id: "f1", state: "new", status: "new", due_on: null }),
      fact({ id: "f3", group: null, prompt: "What does HSTS stand for?", answer: "HTTP Strict Transport Security", status: "due", state: "learning" }),
    ];
    const calls = serve(({ method, path }) => {
      if (method === "GET" && path === "/courses/c1/facts") return json({ summary: { ...SUMMARY, total: 3 }, items });
      if (method === "POST" && path === "/courses/c1/facts") return json({ created: [fact({ id: "f9" })], skipped: [] }, 201);
      if (method === "DELETE" && path === "/facts/f3") return json(fact({ id: "f3", prompt: "What does HSTS stand for?" }));
      if (method === "POST" && path === "/facts/f3/restore") return json(fact({ id: "f3" }));
      return undefined;
    });
    show("/courses/c1", <CourseFactsTab courseId="c1" concepts={[]} />);
    expect(await screen.findByText("Ports")).toBeTruthy();
    expect(screen.getByText("Other")).toBeTruthy();
    expect(screen.getAllByText("both ways")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Learn facts" }).getAttribute("href")).toBe("/review/facts/c1");
    const row = screen.getByText("What does HSTS stand for?").closest("button")!;
    expect(row.textContent).toContain("Due today");

    fireEvent.click(screen.getByRole("button", { name: "+ Add a fact" }));
    const dialog = screen.getByRole("dialog", { name: "Add a fact" });
    fireEvent.change(within(dialog).getByLabelText("Question"), { target: { value: "Which port does Kerberos use?" } });
    fireEvent.change(within(dialog).getByLabelText("Answer"), { target: { value: "88" } });
    fireEvent.change(within(dialog).getByLabelText(/Also accept/), { target: { value: "TCP 88\n\nTCP 88" } });
    fireEvent.click(within(dialog).getByLabelText("Also the other way round"));
    const add = within(dialog).getByRole("button", { name: "Add" }) as HTMLButtonElement;
    expect(add.disabled).toBe(true); // the other way round needs its own question and answer
    fireEvent.change(within(dialog).getByLabelText("Other way round: question"), { target: { value: "Which service uses port 88?" } });
    fireEvent.change(within(dialog).getByLabelText("Other way round: answer"), { target: { value: "Kerberos" } });
    fireEvent.click(add);
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/courses/c1/facts")).toBe(true));
    expect(calls.find((c) => c.method === "POST" && c.path === "/courses/c1/facts")!.body).toEqual({
      facts: [
        {
          prompt: "Which port does Kerberos use?",
          answer: "88",
          accepted: ["TCP 88"],
          concept_id: null,
          reverse: { prompt: "Which service uses port 88?", answer: "Kerberos", accepted: [] },
        },
      ],
    });

    fireEvent.click(row);
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    fireEvent.click(within(screen.getByRole("dialog", { name: "Remove this fact?" })).getByRole("button", { name: "Remove" }));
    expect(await screen.findByText(/Removed “What does HSTS stand for\?”/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Restore" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/facts/f3/restore")).toBe(true));
  });
});

describe("the exam's Facts card", () => {
  const slow: FactsSummary = {
    ...SUMMARY,
    total: 64,
    recalled: 15,
    learning: 5,
    new: 44,
    pace: { ...PACE, enough: false, suggested: 20, until: "2026-12-12", exam: { target_id: "t1", name: "1. kolokvij", date: "2026-12-12" } },
  };

  it("offers more new facts a day and changes nothing unasked", async () => {
    const calls = serve(({ method, path }) => {
      if (path === "/courses/c1/facts") return json({ summary: slow, items: [] });
      if (method === "POST" && path === "/courses/c1/facts/pace") return json(slow);
      return undefined;
    });
    show("/exams/t1", <FactsExamCard courseId="c1" targetId="t1" />);
    expect(await screen.findByText("15 of 64 recalled · 5 learning · 44 new")).toBeTruthy();
    expect(screen.getByText(/not every new fact comes up on at least 3 separate days before 12 Dec 2026/)).toBeTruthy();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "20 a day until 12 Dec 2026" }));
    await waitFor(() => expect(calls.find((c) => c.method === "POST")?.body).toEqual({ boost_per_day: 20, boost_until: "2026-12-12" }));
  });

  it("Keep hides the offer for this exam", async () => {
    serve(({ path }) => (path === "/courses/c1/facts" ? json({ summary: slow, items: [] }) : undefined));
    show("/exams/t1", <FactsExamCard courseId="c1" targetId="t1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Keep 15" }));
    expect(screen.queryByRole("button", { name: /a day until/ })).toBeNull();
    expect(localStorage.getItem("rs-facts-keep-pace-t1")).toBe("1");
  });

  it("is not shown for a course without facts", async () => {
    serve(({ path }) => (path === "/courses/c1/facts" ? json({ summary: { ...SUMMARY, total: 0 }, items: [] }) : undefined));
    show("/exams/t1", <FactsExamCard courseId="c1" targetId="t1" />);
    await waitFor(() => expect(document.querySelector(".card")).toBeNull());
  });

  it("goes on with another round while more are left for today (2026-11-30)", async () => {
    const item = (n: number) => ({ fact_id: `n${n}`, prompt: `Term ${n}?`, new: true, answer: `Meaning ${n}`, sources: [], numeric: false });
    let rounds = 0;
    serve(({ method, path }) => {
      if (path === "/courses/c1/facts/round") return json({ course_id: "c1", summary: SUMMARY, items: [item(rounds++ === 0 ? 1 : 2)] });
      if (path === "/courses/c1/facts") return json({ summary: { ...SUMMARY, due: 0, new_today: 26 }, items: [] });
      if (method === "POST" && path.endsWith("/answers")) return json(outcome({ fact_id: path.split("/")[2]!, answer: "x" }), 201);
      return undefined;
    });
    show("/review/facts/c1", <FactsRoundPage />, "/review/facts/:courseId");
    fireEvent.click(await screen.findByRole("button", { name: "Got it" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Term 1?" }), { target: { value: "Meaning 1" } });
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    expect(await screen.findByText(/It is learning now\./)).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Another round · 26 left today" }));
    expect(await screen.findByText("Term 2?")).toBeTruthy();
  });

  it("lets the learner choose new facts a day, or no limit (2026-11-30)", async () => {
    const calls = serve(({ method, path }) => {
      if (method === "GET" && path === "/courses/c1/facts") return json({ summary: { ...SUMMARY, total: 60, new: 56 }, items: [] });
      if (method === "POST" && path === "/courses/c1/facts/pace") return json({ ...SUMMARY, pace: { ...PACE, per_day: null, base_per_day: null } });
      return undefined;
    });
    show("/courses/c1", <CourseFactsTab courseId="c1" concepts={[]} />);
    expect(await screen.findByText(/Up to 15 new a day\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    const dialog = await screen.findByRole("dialog", { name: "New facts a day" });
    expect((within(dialog).getByRole("spinbutton", { name: "New facts a day" }) as HTMLInputElement).value).toBe("15");
    fireEvent.change(within(dialog).getByRole("spinbutton", { name: "New facts a day" }), { target: { value: "250" } });
    expect(within(dialog).getByText("Enter a number from 1 to 200.")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("radio", { name: /No limit/ }));
    expect(within(dialog).getByText(/All 56 new facts can come today/)).toBeTruthy();
    expect(within(dialog).getByText(/At 56 new today, expect most of them to come back/)).toBeTruthy();
    const saveBtn = within(dialog).getByRole("button", { name: "Save" }) as HTMLButtonElement;
    expect(saveBtn.disabled).toBe(false);
    fireEvent.click(saveBtn);
    await waitFor(() => expect(calls.find((c) => c.path === "/courses/c1/facts/pace")?.body).toEqual({ no_limit: true }));
  });
});
