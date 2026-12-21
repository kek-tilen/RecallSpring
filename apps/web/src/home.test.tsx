import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { PomodoroProvider } from "./components/Pomodoro";
import { HomePage, examGreeting, greeting, todaySentence } from "./pages/Home";
import type { Dashboard, PlanItem, TargetCapacity } from "./types";

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  try {
    localStorage.clear();
  } catch {
    /* none */
  }
});

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

const ITEM: PlanItem = {
  category: "Learn next",
  concept_id: "c1",
  term: "IEEE 754",
  course_id: "k1",
  course_title: "Computer Architecture",
  course_kind: "course",
  focus: false,
  why_selected: "Next in your material.",
  estimated_minutes: 25,
  target: "1st midterm",
  band: "emerging",
  study_status: "not_studied",
  difficulty: 3,
  difficulty_source: "default",
  sections: [],
};

const TARGET: TargetCapacity = {
  course_id: "k1",
  course_title: "Computer Architecture",
  target_id: "t1",
  target: "1st midterm",
  due_date: "2026-11-27",
  days_left: 4,
  concepts_in_scope: 12,
  remaining_minutes: 200,
  available_minutes: 400,
  status: "ok",
  message: "On track.",
};

function dashboard(over: Partial<Dashboard["plan"]> = {}, courses = 1): Dashboard {
  return {
    plan: {
      available_minutes: 60,
      planned_minutes: 45,
      maintenance_percent: 10,
      items: [ITEM, { ...ITEM, category: "Review due", concept_id: "c2", term: "Two's complement" }],
      targets: [TARGET],
      message: null,
      note: "",
      interests: null,
      focus: null,
      ...over,
    },
    attention: [{ kind: "backup", id: null, course_id: null, title: "Make a backup", text: null }],
    counts: { courses, sources: 1, concepts: 12, notes: 0, answers: 0, grades: 0, simulations: 0 },
    recent: [],
  };
}

function renderHome(d: Dashboard, assistant: string | null = "chatgpt", items: object[] = [], courses: object[] = []) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input instanceof Request ? input.url : input);
    if (url.includes("/dashboard")) return json(d);
    // the due count follows the Review page; here the plan's reviews are the ones due
    if (url.includes("/reviews/due"))
      return json({ items: d.plan.items.filter((i) => i.category === "Review due" || i.category === "Relearn").map((i) => ({ ...i, is_due: true })), note: "" });
    if (url.includes("/focus/summary"))
      return json({ today: { date: "2026-11-23", minutes: 0, sessions: 0 }, days: [], week_minutes: 50, by_course: [], recent: [], removed: [], restore_days: 30 });
    if (url.includes("/auth/session")) return json({ user: { id: "u", username: "u", timezone: "UTC", assistant, greeting_name: "Tina" }, expires_at: "x" });
    if (url.includes("/settings/assistants")) return json({ items, in_use: null, chosen: assistant, mix: [] });
    if (/\/courses(\?|$)/.test(url)) return json(courses);
    if (/\/(sources|course-groups)(\?|$)/.test(url)) return json([]);
    if (url.includes("/overview/week")) return json({ summary: ["2 answers this week."] });
    return json({});
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <PomodoroProvider>
          <HomePage />
        </PomodoroProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("calm home (ADR-012, variant A)", () => {
  it("greets by time of day", () => {
    expect(greeting(8)).toBe("Good morning");
    expect(greeting(14)).toBe("Good afternoon");
    expect(greeting(21)).toBe("Good evening");
    expect(greeting(2)).toBe("Good evening");
    expect(greeting(9, " Tina ")).toBe("Good morning, Tina");
    expect(greeting(9, "  ")).toBe("Good morning");
  });

  it("exam day: an encouraging line instead, the same all day, and the day before (2026-11-30)", () => {
    const t = (days_left: number) => ({ target_id: `t${days_left}`, days_left }) as TargetCapacity;
    const morning = new Date(2026, 11, 3, 8);
    const noon = new Date(2026, 11, 3, 13);
    const line = examGreeting([t(5), t(0)], morning, "Tina");
    expect(line).toMatch(/, Tina$/);
    expect(line).not.toMatch(/^Good morning/);
    expect(examGreeting([t(0)], noon, "Tina")).toBe(line); // not random per refresh
    expect(examGreeting([t(0)], new Date(2026, 11, 3, 20))).toMatch(/done|made it/);
    expect(examGreeting([t(1)], morning)).toMatch(/tomorrow|Almost|One more day/);
    expect(examGreeting([t(2)], morning)).toBeNull();
    expect(examGreeting([t(-1)], morning)).toBeNull(); // passed
    expect(examGreeting([], morning)).toBeNull();
    // other days may pick another phrase, from the same few
    const days = new Set(Array.from({ length: 20 }, (_, k) => examGreeting([t(0)], new Date(2026, 11, k + 1, 9))));
    expect(days.size).toBeGreaterThan(1);
  });

  it("says one sentence about the nearest date and today's work", () => {
    expect(todaySentence(dashboard())).toBe("1st midterm in Computer Architecture is in 4 days. Today's plan is about 45 minutes.");
    expect(todaySentence(dashboard({ targets: [{ ...TARGET, days_left: 1 }] }))).toContain("is tomorrow.");
    expect(todaySentence(dashboard({ targets: [], items: [] }))).toBe("Nothing is planned for today, so you're free to explore.");
  });

  it("shows the next step beside the plan button, today's plan, the week and today in detail", async () => {
    renderHome(dashboard());
    // the greeting is there while the page loads (2026-11-29); the name follows with the session
    expect((await screen.findByRole("heading", { level: 1, name: /Tina$/ })).textContent).toMatch(/^Good (morning|afternoon|evening), Tina$/);
    const next = screen.getByRole("region", { name: "Next step" });
    expect(next.querySelector("a.btn")?.textContent).toBe("Open concept");
    // today's plan across all courses can be taken to an assistant (2026-11-26), beside the next step (2026-11-27)
    expect(within(next).getByRole("button", { name: "Go through today's plan in…" }).getAttribute("aria-haspopup")).toBe("menu");
    const plan = screen.getByRole("region", { name: "Today's plan" });
    expect(plan.textContent).toContain("IEEE 754 · Computer Architecture · learn");
    expect(plan.textContent).toContain("Two's complement");

    const week = screen.getByRole("region", { name: "This week" });
    expect(week.textContent).toContain("1st midterm · Fri 27 Nov"); // short date, no year
    expect(week.textContent).toContain("Computer Architecture");
    expect(within(week).getByRole("link", { name: "Weekly review" }).getAttribute("href")).toBe("/week");
    await waitFor(() => expect(week.textContent).toContain("Reviews today1"));
    expect(week.querySelectorAll(".home-strip li")).toHaveLength(7);
    expect(await screen.findByText("50 min")).toBeTruthy();
    expect(screen.queryByText(/streak/i)).toBeNull();

    // today in detail is open by default; hiding it is remembered
    expect(screen.getByText("Full plan")).toBeTruthy();
    expect(screen.getByText("Exams and midterms")).toBeTruthy();
    expect(screen.getByText("Make a backup")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hide" }));
    expect(screen.queryByText("Full plan")).toBeNull();
    expect(localStorage.getItem("rs.home.detail")).toBe("hidden");
    expect(screen.getByRole("button", { name: "Show" }).getAttribute("aria-expanded")).toBe("false");
  });

  it("says that somebody can set the password also when Today in detail is hidden (2026-12-18)", async () => {
    localStorage.setItem("rs.home.detail", "hidden");
    const d = dashboard();
    d.attention.push({ kind: "account", id: "n1", course_id: null, title: "The operator made a link", text: "If you did not ask for it, cancel the link." });
    renderHome(d);
    const account = await screen.findByRole("region", { name: "Your account" });
    expect(within(account).getByRole("link", { name: "The operator made a link" }).getAttribute("href")).toBe("/settings#sign-in");
    fireEvent.click(screen.getByRole("button", { name: "Show" }));
    expect(screen.getAllByText("The operator made a link")).toHaveLength(1); // once, not in Needs attention too
    expect(screen.getByText("Make a backup")).toBeTruthy();
  });

  it("links quietly to Why this plan for the exams today's plan works towards (ADR-013 §4)", async () => {
    const other = { ...TARGET, course_id: "k2", course_title: "Statistics", target_id: "t2", target: "Exam" };
    const items = [ITEM, { ...ITEM, concept_id: "c3", course_id: "k2", course_title: "Statistics", target: "Exam" }];
    renderHome(dashboard({ items: [...items, { ...ITEM, concept_id: "c4", target: null }], targets: [TARGET, other] }));
    const why = await screen.findByRole("link", { name: "Why this plan for 1st midterm in Computer Architecture" });
    expect(why.getAttribute("href")).toBe("/exams/t1#why");
    expect(screen.getByRole("link", { name: "1st midterm, Computer Architecture" }).getAttribute("href")).toBe("/exams/t1#why");
    expect(screen.getByRole("link", { name: "Exam, Statistics" }).getAttribute("href")).toBe("/exams/t2#why");
  });

  it("keeps the first-course hint visible before any course exists, also with everything shown", async () => {
    localStorage.setItem("rs-getting-started-off", "u");
    renderHome(dashboard({ items: [], targets: [] }, 0));
    expect(await screen.findByText("Add your first course")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Next step" })).toBeNull();
  });

  it("counts a weak concept's next try before its exam as a review and marks quick checks (ADR-014)", async () => {
    const relearn: PlanItem = { ...ITEM, category: "Relearn", concept_id: "c4", term: "Bias", depth: "relearn", estimated_minutes: 10 };
    const quick: PlanItem = { ...ITEM, category: "Review due", concept_id: "c5", term: "Mantissa", depth: "quick", estimated_minutes: 3 };
    renderHome(dashboard({ items: [relearn, quick] }));
    const next = await screen.findByRole("region", { name: "Next step" });
    expect(next.querySelector("a.btn")?.textContent).toBe("Start reviews");
    expect(screen.getByRole("region", { name: "Today's plan" }).textContent).toContain("Bias · Computer Architecture · try again");
    await waitFor(() => expect(screen.getByRole("region", { name: "This week" }).textContent).toContain("Reviews today2"));
    expect(screen.getByText("3 min · quick check")).toBeTruthy();
  });
});

describe("Today (UI direction, 2026-11-27)", () => {
  it("lists the exams ahead in the week panel, each opening its exam with its status", async () => {
    renderHome(dashboard());
    const week = await screen.findByRole("region", { name: "This week" });
    const exam = week.querySelector('.home-exams a[href="/exams/t1"]');
    expect(exam?.textContent).toBe("1st midterm · Fri 27 NovComputer Architecture");
    expect(week.querySelector(".home-exams")?.textContent).toContain("On track");
  });

  it("asks which assistant only when none is chosen, not when several are on purpose", async () => {
    renderHome(dashboard(), "mix");
    await screen.findByRole("heading", { level: 1 });
    await screen.findByRole("region", { name: "Today's plan" });
    expect(screen.queryByText(/Which assistant do you study with/)).toBeNull();
    cleanup();
    vi.restoreAllMocks();
    renderHome(dashboard(), null);
    expect(await screen.findByText(/Which assistant do you study with/)).toBeTruthy();
  });
});

describe("connect your assistant (first steps, 2026-12-10)", () => {
  it("asks to connect a chosen assistant until one has connected, and Not now hides it in this browser", async () => {
    window.localStorage.removeItem("rs-connect-later");
    renderHome(dashboard(), "claude", [{ key: "claude", connected: false, tokens: 0, last_used_at: null }]);
    const note = await screen.findByRole("note");
    expect(note.textContent).toContain("Connect your assistant");
    expect(within(note).getByRole("link", { name: "Connect" }).getAttribute("href")).toBe("/welcome");
    fireEvent.click(within(note).getByRole("button", { name: "Not now" }));
    expect(screen.queryByRole("note")).toBeNull();
    expect(window.localStorage.getItem("rs-connect-later")).toBe("u");
    cleanup();
    vi.restoreAllMocks();
    window.localStorage.removeItem("rs-connect-later");
    renderHome(dashboard(), "claude", [{ key: "claude", connected: true, tokens: 0, sign_ins: 1, last_used_at: null }]);
    await screen.findByRole("region", { name: "Today's plan" });
    await waitFor(() => expect(screen.queryByRole("note")).toBeNull());
  });
});

describe("the next exams first (2026-11-30)", () => {
  it("names today's exam, asks how a past one went, offers to keep resting material and says what waits", async () => {
    const d = dashboard({
      targets: [{ ...TARGET, days_left: 0, status: "at_risk" }],
      exam_today: [{ target_id: "t1", target: "1st midterm", course_id: "k1", course_title: "Computer Architecture", warm_up: { items: [{ concept_id: "c9", term: "Cache lines" }], minutes: 2, run_id: null, done: null } }],
      ask_outcome: [{ target_id: "t0", target: "Quiz 1", course_id: "k2", course_title: "Statistics", due_date: "2026-11-20" }],
      resting: [{ target_id: "t5", target: "1st midterm", course_id: "k3", course_title: "Networks", concepts: 21 }],
      maintenance_waiting: { count: 16, status: "at_risk" },
    });
    renderHome(d);
    const notices = await screen.findByRole("region", { name: "Exams" });
    // the exam today has its own card first, with the warm-up (2026-12-02)
    const exam = screen.getByRole("region", { name: "1st midterm today" });
    expect(exam.textContent).toContain("1st midterm in Computer Architecture is today.");
    expect(exam.textContent).toContain("Warm-up: 1 short question, about 2 minutes.");
    expect(within(exam).getByText("Cache lines")).toBeTruthy();
    expect(within(exam).getByRole("link", { name: "Warm up" }).getAttribute("href")).toBe("/warm-up/t1");
    expect(notices.textContent).not.toContain("is today");
    expect(notices.textContent).toContain("How did Quiz 1 in Statistics go?");
    expect(within(notices).getByRole("link", { name: "The date moved" }).getAttribute("href")).toBe("/courses/k2?tab=targets");
    expect(notices.textContent).toContain("the reviews of its 21 concepts stop here");
    expect(notices.textContent).toContain("Reviews of passed exams wait while an exam is at risk (16 due). They stay in Review whenever you want them.");
    expect(within(notices).queryByRole("button", { name: /Add 2/ })).toBeNull(); // no call to action (2026-11-30)
    expect(screen.getAllByText("Today").length).toBeGreaterThan(0); // the exam day's chip instead of At risk

    const calls = vi.mocked(fetch).mock.calls;
    fireEvent.click(within(notices).getByRole("button", { name: "Passed" }));
    await waitFor(() => expect(calls.some(([u, o]) => String(u).includes("/targets/t0") && (o as RequestInit)?.method === "PATCH")).toBe(true));
    const passed = calls.find(([u]) => String(u).includes("/targets/t0"))!;
    expect(JSON.parse(String((passed[1] as RequestInit).body))).toEqual({ status: "passed" });

    fireEvent.click(within(notices).getByRole("button", { name: "Keep it in memory instead" }));
    await waitFor(() => expect(calls.some(([u]) => String(u).includes("/targets/t5"))).toBe(true));
    const kept = calls.find(([u]) => String(u).includes("/targets/t5"))!;
    expect(JSON.parse(String((kept[1] as RequestInit).body))).toEqual({ goal: "long_term" });
  });

  it("OK hides the resting notice on this device", async () => {
    renderHome(dashboard({ resting: [{ target_id: "t5", target: "1st midterm", course_id: "k3", course_title: "Networks", concepts: 2 }] }));
    const notices = await screen.findByRole("region", { name: "Exams" });
    fireEvent.click(within(notices).getByRole("button", { name: "OK" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Exams" })).toBeNull());
    expect(localStorage.getItem("rs.resting.seen.t5")).toBe("1");
  });

  it("on the exam day with nothing else planned, says so", () => {
    const d = dashboard({ items: [], targets: [{ ...TARGET, days_left: 0 }], exam_today: [{ target_id: "t1", target: "1st midterm", course_id: "k1", course_title: "Computer Architecture", warm_up: { items: [], minutes: 0, run_id: null, done: null } }] });
    expect(todaySentence(d)).toBe("1st midterm in Computer Architecture is today. Nothing else is planned today.");
  });

  it("the warm-up takes the primary button that day and says how it went once done", async () => {
    const exam = (warm: Record<string, unknown>) => [
      { target_id: "t1", target: "1st midterm", course_id: "k1", course_title: "Computer Architecture", warm_up: { items: [{ concept_id: "c9", term: "Cache lines" }], minutes: 10, run_id: null, done: null, ...warm } },
    ];
    renderHome(dashboard({ targets: [{ ...TARGET, days_left: 0 }], exam_today: exam({}) }));
    const card = await screen.findByRole("region", { name: "1st midterm today" });
    expect(within(card).getByRole("link", { name: "Warm up" }).className).toContain("primary");
    const next = screen.getByRole("region", { name: "Next step" });
    expect(within(next).getAllByRole("link")[0]!.className).not.toContain("primary");
    cleanup();

    renderHome(dashboard({ targets: [{ ...TARGET, days_left: 0 }], exam_today: exam({ run_id: "r1" }) }));
    expect(await screen.findByRole("link", { name: "Continue warm-up" })).toBeTruthy();
    cleanup();

    renderHome(dashboard({ targets: [{ ...TARGET, days_left: 0 }], exam_today: exam({ run_id: "r1", done: { answered: 5, got_it: 4, not_yet: ["Cache lines"], total: 5 } }) }));
    const done = await screen.findByRole("region", { name: "1st midterm today" });
    expect(done.textContent).toContain("Warmed up · 4 of 5 felt solid. Good luck.");
    expect(within(done).queryByRole("link")).toBeNull();
    const after = screen.getByRole("region", { name: "Next step" });
    expect(within(after).getAllByRole("link")[0]!.className).toContain("primary");
  });
});

describe("getting started (2026-12-21)", () => {
  const fresh = (counts: Partial<Dashboard["counts"]> = {}, attention: Dashboard["attention"] = []): Dashboard => ({
    ...dashboard({ items: [], targets: [], planned_minutes: 0 }, 0),
    attention,
    counts: { courses: 0, sources: 0, concepts: 0, notes: 0, answers: 0, grades: 0, simulations: 0, facts: 0, ...counts },
  });
  const ALGO = [{ id: "k1", title: "Algorithms", kind: "course" }];
  const CONNECTED = [{ key: "claude", connected: true, tokens: 0, last_used_at: null }];

  it("before anything else, only one step: connect the chosen assistant", async () => {
    renderHome(fresh(), "claude");
    expect(await screen.findByRole("heading", { name: "Connect Claude" })).toBeTruthy();
    expect(screen.getByText(/Getting started · 1 of 4/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Connect Claude" }).getAttribute("href")).toBe("/welcome");
    expect(screen.queryByText("Today in detail")).toBeNull();
    expect(screen.queryByText("Needs attention")).toBeNull();
    expect(screen.queryByText("Recent activity")).toBeNull();
    expect(screen.queryByText(/What RecallSpring holds/)).toBeNull();
    expect(screen.getByRole("button", { name: "Add a course yourself" })).toBeTruthy();
  });

  it("once connected, plan the semester in the chat, with a prompt to copy", async () => {
    renderHome(fresh(), "claude", CONNECTED);
    expect(await screen.findByRole("heading", { name: "Plan your semester in Claude" })).toBeTruthy();
    expect(screen.getByText(/Getting started · 2 of 4/)).toBeTruthy();
    expect(screen.getByText(/^Plan my semester with RecallSpring/)).toBeTruthy();
  });

  it("without an assistant: add the first course, three steps", async () => {
    renderHome(fresh(), null);
    expect(await screen.findByRole("heading", { name: "Add your first course" })).toBeTruthy();
    expect(screen.getByText(/Getting started · 1 of 3/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "New course" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Studying with an assistant? Connect one" })).toBeTruthy();
  });

  it("a course without material: add the material, its formats behind What can I add?", async () => {
    renderHome(fresh({ courses: 1 }), "claude", CONNECTED, ALGO);
    expect(await screen.findByRole("heading", { name: "Add your material to Algorithms" })).toBeTruthy();
    expect(screen.getByText(/Getting started · 3 of 4/)).toBeTruthy();
    expect(screen.getByText("What can I add?")).toBeTruthy();
    expect(screen.queryByText(/free to explore/)).toBeNull();
  });

  it("material in, nothing studied: start studying in the chat", async () => {
    renderHome(fresh({ courses: 1, sources: 3 }), "claude", CONNECTED, ALGO);
    expect(await screen.findByRole("heading", { name: "Start studying Algorithms" })).toBeTruthy();
    expect(screen.getByText(/Getting started · 4 of 4/)).toBeTruthy();
    expect(screen.getByText(/explains the first topic from your material/)).toBeTruthy();
  });

  it("what needs attention still shows, and How it works opens in place", async () => {
    renderHome(fresh({}, [{ kind: "backup", id: null, course_id: null, title: "Make a backup", text: null }]), null);
    expect(await screen.findByText("Make a backup")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "How it works (1 min)" }));
    expect(await screen.findByText(/Four steps, the same for every course/)).toBeTruthy();
  });

  it("Show everything opens the full Today and is remembered in this browser", async () => {
    renderHome(fresh(), null);
    fireEvent.click(await screen.findByRole("button", { name: "Show everything" }));
    expect(await screen.findByText("Today in detail")).toBeTruthy();
    expect(localStorage.getItem("rs-getting-started-off")).toBe("u");
  });

  it("after the first answer: the normal Today, attention only when it holds something, no doubled caught up", async () => {
    const d = { ...fresh({ courses: 1, sources: 3, concepts: 4, answers: 1 }), plan: { ...fresh().plan, message: "You're caught up. Continue a topic or browse your library." } };
    d.recent = [{ at: "2026-12-21T14:00:00Z", kind: "audit", type: "profile.changed", text: "Profile changed", detail: null, entity_type: null, entity_id: null, label: null }];
    renderHome(d, "claude", CONNECTED, ALGO);
    expect(await screen.findByText("Today in detail")).toBeTruthy();
    expect(screen.queryByText(/Getting started/)).toBeNull();
    expect(screen.queryByText("Needs attention")).toBeNull();
    expect(screen.queryByText("Profile changed")).toBeNull();
    expect(screen.getAllByText("You're caught up. Continue a topic or browse your library.")).toHaveLength(1);
  });

  it("a facts-only learner has started too", async () => {
    renderHome(fresh({ courses: 1, facts: 20 }), null, [], ALGO);
    expect(await screen.findByText("Today in detail")).toBeTruthy();
    expect(screen.queryByText(/Getting started/)).toBeNull();
  });

  it("says that the plan starts from material, not that the learner is free to explore", () => {
    expect(todaySentence(fresh({ courses: 1 }))).toBe("Add material to a course, and the plan starts from it.");
  });
});
