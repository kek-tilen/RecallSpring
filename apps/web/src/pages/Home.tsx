import { useState, type CSSProperties, type ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { request } from "../api";
import { assistantWords, useAssistant, type AssistantWords } from "../assistant";
import { RemoteSteps, useConnectorPoll } from "../components/Assistants";
import { CopyButton } from "../components/Copy";
import { HowItWorks } from "../components/HowItWorks";
import { EventList } from "./History";
import { ServerMessageNotice } from "../components/ServerMessage";
import { StudyIn } from "../components/StudyIn";
import { Upload } from "../components/Upload";
import { WaitingForGrade } from "../components/WaitingForGrade";
import { WaitingForOk } from "../components/WaitingForOk";
import { Async, Card, Empty, ErrorNote, Modal, StudyChip } from "../components/ui";
import { longToday, nextDays, plural, shortDay } from "../format";
import { useAssistants, useCourses, useDashboard, useDueCount, useFocusSummary, useSession } from "../queries";
import { CourseDot, cc } from "../components/organise";
import { usePomodoro } from "../components/Pomodoro";
import type { AssistantKey, AttentionItem, Dashboard, FocusSummary, PlanItem, TargetCapacity, User } from "../types";

// Home (ADR-012, owner 2026-11-23: variants A1 + A2): a calm two-column top (greeting, one sentence, one next step,
// the week) and "Today in detail" below, open by default. No streaks or other pressure counters.

const CATEGORY_TONE: Record<PlanItem["category"], string> = {
  "Learn next": "chip solid",
  "Review due": "chip warn",
  Relearn: "chip warn",
  Strengthen: "chip warn",
  Practice: "chip good",
  Maintain: "chip",
};

const CAPACITY: Record<TargetCapacity["status"], { tone: string; label: string }> = {
  ok: { tone: "chip good", label: "On track" },
  tight: { tone: "chip warn", label: "Tight" },
  at_risk: { tone: "chip bad", label: "At risk" },
};

function attentionLink(a: AttentionItem): string {
  if (a.kind === "source" && a.id) return `/library/${a.id}`;
  if (a.kind === "quiz" && a.id) return `/simulations/${a.id}`;
  if (a.kind === "duplicates") return "/exams";
  if (a.kind === "backup") return "/settings#backups";
  if (a.kind === "cloud") return "/settings#cloud-copy";
  if (a.kind === "offsite") return "/settings#offsite-copy";
  if (a.kind === "export") return "/settings#export";
  if (a.kind === "drive") return "/settings#drive";
  if (a.kind === "account" && a.id === "second_step") return "/settings#two-step";
  if (a.kind === "account" && a.id === "terms") return "/settings#terms";
  if (a.kind === "account" || a.kind === "email") return "/settings#sign-in";
  return "/history";
}

/** How to start, for the assistant chosen in Settings → Profile. */
function firstCourseHint(a: AssistantWords): ReactNode {
  switch (a.key) {
    case "claude":
      return (
        <>
          Start with a planning chat in Claude: tell it your courses, midterm and exam dates, scope and material. The{" "}
          <Link to="/guide">Guide</Link> has prompts to copy. Everything Claude saves appears here.
        </>
      );
    case "codex":
    case "antigravity":
      return (
        <>
          Open the Planning folder (Documents\RecallSpring Study) in {a.name} and tell it your courses, midterm and exam dates, scope and
          material. The <Link to="/guide">Guide</Link> has prompts to copy. Everything {a.name} saves appears here.
        </>
      );
    case "chatgpt":
      return (
        <>
          Add your material under <Link to="/library">Library</Link>, then start a <strong>Planning</strong> conversation in{" "}
          <Link to="/chat">Chat</Link> and tell ChatGPT your courses, midterm and exam dates, scope and material. The <Link to="/guide">Guide</Link>{" "}
          has prompts to copy.
        </>
      );
    default:
      return (
        <>
          <Link to="/welcome">Choose your assistant</Link> to see how to start: it sets up your courses and midterm and exam dates with you.
          Your material goes under <Link to="/library">Library</Link>.
        </>
      );
  }
}

function continueHint(a: AssistantWords, course: string): ReactNode {
  switch (a.key) {
    case "claude":
      return (
        <>
          Open the <strong>{course}</strong> project in Claude and say “Start studying”.
        </>
      );
    case "codex":
    case "antigravity":
      return (
        <>
          Open the <strong>{course}</strong> folder in {a.name} and say “Start studying”.
        </>
      );
    case "chatgpt":
      return (
        <>
          In <Link to="/chat">Chat</Link>, pick <strong>{course}</strong> under Study and say “Start studying”.
        </>
      );
    default:
      return (
        <>
          Study <strong>{course}</strong> with your assistant: say “Start studying”.
        </>
      );
  }
}

/** Good morning / afternoon / evening by the learner's clock, with the name they chose in Settings (if any). */
export function greeting(hour: number, name?: string | null): string {
  const base = hour >= 5 && hour < 12 ? "Good morning" : hour >= 12 && hour < 18 ? "Good afternoon" : "Good evening";
  return name?.trim() ? `${base}, ${name.trim()}` : base;
}

/*
 * Exam day (2026-11-30): a short encouraging line instead of Good morning, on the day of the nearest exam or midterm
 * and the day before. One phrase per day, picked from the date (the same on every refresh), never random.
 */
const EXAM_DAY = ["Good luck today", "Exam day. You've got this", "Trust your preparation", "Exam day. One question at a time", "Today you show what you know"];
const EXAM_EVENING = ["Exam day done. Rest well", "You made it through exam day"];
const EXAM_EVE = ["Exam tomorrow. Light review, early night", "Almost there", "One more day. Rest counts too"];

function pickFor(day: string, list: readonly string[]): string {
  let h = 0;
  for (const ch of day) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return list[h % list.length]!;
}

export function examGreeting(targets: TargetCapacity[], now: Date, name?: string | null): string | null {
  const nearest = Math.min(...targets.filter((t) => t.days_left >= 0).map((t) => t.days_left));
  if (nearest > 1) return null; // also when there is no exam ahead (Infinity)
  const day = `${now.getFullYear()}-${now.getMonth() + 1}-${now.getDate()}`;
  const hour = now.getHours();
  const list = nearest === 1 ? EXAM_EVE : hour >= 18 ? EXAM_EVENING : EXAM_DAY;
  const base = pickFor(day, list);
  return name?.trim() ? `${base}, ${name.trim()}` : base;
}

function inDays(n: number): string {
  if (n <= 0) return "today";
  if (n === 1) return "tomorrow";
  return `in ${n} days`;
}

/** "today", "tomorrow" or "Mon 30 Nov". */
function when(t: TargetCapacity): string {
  return t.days_left <= 1 ? inDays(t.days_left) : shortDay(t.due_date);
}

/** One sentence about today: the nearest exam or midterm and today's work. */
export function todaySentence(d: Dashboard): string {
  const next = [...d.plan.targets].filter((t) => t.days_left >= 0).sort((x, y) => x.days_left - y.days_left)[0];
  const exam = next ? `${next.target} in ${next.course_title} is ${inDays(next.days_left)}.` : "";
  const work =
    d.plan.items.length === 0
      ? d.plan.exam_today?.length
        ? "Nothing else is planned today."
        : d.counts.sources + d.counts.concepts === 0
          ? "Add material to a course, and the plan starts from it." // not "free to explore": nothing can be planned yet
          : "Nothing is planned for today, so you're free to explore."
      : `Today's plan is about ${d.plan.planned_minutes} minutes.`;
  return exam ? `${exam} ${work}` : work;
}

const SHORT_TAG: Record<PlanItem["category"], string> = {
  "Learn next": "Learn",
  "Review due": "Review",
  Relearn: "Try again",
  Strengthen: "Strengthen",
  Practice: "Practise",
  Maintain: "Keep fresh",
};

/** Due reviews, including a weak concept's next try before its exam (ADR-014). */
export function isReview(item: PlanItem): boolean {
  return item.category === "Review due" || item.category === "Relearn";
}

/** ADR-013 §4: the exam a plan item works towards, for a quiet "Why?" link to Why this plan on its Readiness page. */
export function examFor(d: Dashboard, item: PlanItem): TargetCapacity | null {
  if (!item.target) return null;
  return d.plan.targets.find((t) => t.course_id === item.course_id && t.target === item.target) ?? null;
}

function WhyLink({ exam }: { exam: TargetCapacity }) {
  return (
    <Link to={`/exams/${exam.target_id}#why`} className="muted why-link" aria-label={`Why this plan for ${exam.target} in ${exam.course_title}`}>
      Why?
    </Link>
  );
}

/** The next step: one primary button beside "Go through today's plan in…" (UI direction, 2026-11-27). */
function NextStep({ item, a: inUse, secondary = false }: { item: PlanItem; a: AssistantWords; secondary?: boolean }) {
  // A course's "Usually studied in" (2026-11-27) names that assistant for it; otherwise the one in use.
  const courses = useCourses().data;
  const usual = Array.isArray(courses) ? courses.find((c) => c.id === item.course_id)?.usually_studied_in : null;
  const a = usual ? assistantWords(usual) : inUse;
  const button = isReview(item)
    ? { to: "/review", label: "Start reviews" }
      : a.key === "chatgpt"
        ? { to: "/chat", label: "Open Chat" }
        : { to: `/concepts/${item.concept_id}`, label: "Open concept" };
  return (
    <section className="home-next" aria-label="Next step">
      <div className="home-actions">
        {/* On an exam day the warm-up is the primary button (2026-12-02). */}
        <Link to={button.to} className={secondary ? "btn" : "btn primary"}>
          {button.label}
        </Link>
        <StudyIn />
      </div>
      {!isReview(item) && <p className="small muted">{continueHint(a, item.course_title)}</p>}
    </section>
  );
}

/** "10 reviews · 3 to learn · 2 more": what today's plan holds, by kind. */
export function planParts(items: PlanItem[]): string {
  const reviews = items.filter(isReview).length;
  const learn = items.filter((i) => i.category === "Learn next").length;
  const other = items.length - reviews - learn;
  return [
    reviews ? plural(reviews, "review") : "",
    learn ? `${learn} to learn` : "",
    other ? `${other} ${reviews || learn ? "more" : other === 1 ? "step" : "steps"}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * Today as an instrument card (2026-12-05): about how many minutes, what they hold, the nearest exam, and a ring of the
 * minutes focused today against today's study time from Settings. The next step's buttons sit inside it.
 */
function TodayHero({ d, focused, children }: { d: Dashboard; focused: number; children: ReactNode }) {
  const next = d.plan.items[0];
  const exam = [...d.plan.targets].filter((t) => t.days_left >= 0).sort((x, y) => x.days_left - y.days_left)[0];
  const why = next ? examFor(d, next) : null;
  const goal = d.plan.available_minutes;
  const pct = goal > 0 ? Math.min(100, Math.round((focused / goal) * 100)) : 0;
  return (
    <section className="home-hero instrument" aria-label="Today">
      <div className="home-hero-top">
        <div>
          <p className="home-hero-title">About {plural(d.plan.planned_minutes, "minute")} today</p>
          <p className="home-hero-meta">
            {planParts(d.plan.items)}
            {exam && ` · ${exam.target} in ${exam.course_title} ${inDays(exam.days_left)}`}
            {why && (
              <>
                {" "}
                <WhyLink exam={why} />
              </>
            )}
          </p>
        </div>
        {goal > 0 && (
          <span
            className="home-ring"
            style={{ "--p": pct } as CSSProperties}
            role="img"
            aria-label={`${focused} of ${goal} minutes focused today`}
            title={`${focused} of ${goal} minutes focused today`}
          >
            <span aria-hidden="true">{pct}%</span>
          </span>
        )}
      </div>
      {children}
    </section>
  );
}

/** Today's plan, quietly: the first few items as "term · course · kind" with their minutes. The full plan is below. */
function TodayPlan({ items }: { items: PlanItem[] }) {
  if (items.length === 0) return null;
  return (
    <section className="home-plan" aria-labelledby="home-plan-title">
      <h2 id="home-plan-title" className="home-h">
        Today's plan
      </h2>
      <ul>
        {items.map((i) => (
          <li key={`${i.category}-${i.concept_id}`} className="row-link">
            <span className="home-plan-what">
              <Link to={`/concepts/${i.concept_id}`} className="row-link-main">
                {i.term}
              </Link>
              <span className="muted">
                {" "}
                · {i.course_title} · {SHORT_TAG[i.category].toLowerCase()}
              </span>
            </span>
            <span className="chip home-mins">{i.estimated_minutes} min</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** "On track", "Tight", "At risk", or "Today" on the exam day itself (nothing of it is planned then). */
function Status({ t }: { t: TargetCapacity }) {
  if (t.days_left === 0) return <span className="chip solid">Today</span>;
  return <span className={CAPACITY[t.status].tone}>{CAPACITY[t.status].label}</span>;
}

/** An exam day's warm-up is offered (not yet done): it takes the primary button. */
export function warmUpOffered(d: Dashboard): boolean {
  return (d.plan.exam_today ?? []).some((e) => e.warm_up.items.length > 0 && !e.warm_up.done);
}

/**
 * An exam today (2026-12-02): nothing of it is planned; first on Today, with an optional warm-up of up to five short
 * questions on what weighs most on its past papers and is almost solid. Once done it says how it felt.
 */
function ExamToday({ d }: { d: Dashboard }) {
  const today = d.plan.exam_today ?? [];
  if (!today.length) return null;
  return (
    <>
      {today.map((e) => {
        const w = e.warm_up;
        return (
          <section key={e.target_id} className="home-exam-today" aria-label={`${e.target} today`}>
            <p>
              <strong>
                {e.target} in {e.course_title} is today.
              </strong>
            </p>
            {w.done ? (
              <p className="small">
                {w.done.answered > 0
                  ? `Warmed up · ${w.done.got_it} of ${w.done.answered} felt solid. Good luck.`
                  : "Good luck."}
              </p>
            ) : w.items.length > 0 ? (
              <>
                <p className="small">
                  Warm-up: {plural(w.items.length, "short question")}, about {plural(Math.max(1, w.minutes), "minute")}. Things that
                  weigh most on the past papers and that you almost have. Nothing new.
                </p>
                <ul className="warm-chips" aria-label="Warm-up concepts">
                  {w.items.map((i) => (
                    <li key={i.concept_id} className="chip">
                      {i.term}
                    </li>
                  ))}
                </ul>
                <div className="home-actions">
                  <Link to={`/warm-up/${e.target_id}`} className="btn primary">
                    {w.run_id ? "Continue warm-up" : "Warm up"}
                  </Link>
                </div>
                <p className="tiny muted">Optional. Answers count like any answer; nothing is scheduled for today.</p>
              </>
            ) : (
              <p className="small">Nothing of it is planned today.</p>
            )}
          </section>
        );
      })}
    </>
  );
}

const RESTING_SEEN = "rs.resting.seen.";

function seen(targetId: string): boolean {
  try {
    return localStorage.getItem(RESTING_SEEN + targetId) === "1";
  } catch {
    return false;
  }
}

/**
 * The next exams first (2026-11-30): how a past date went, material learnt only for a passed exam (its reviews rest),
 * and reviews of passed material that wait while an exam is at risk. An exam today has its own card (ExamToday).
 * Suggestions only: everything stays in Review and on the course pages.
 */
function ExamNotices({ d }: { d: Dashboard }) {
  const qc = useQueryClient();
  const [dismissed, setDismissed] = useState<string[]>([]);
  const change = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Record<string, string> }) =>
      request(`/targets/${id}`, { method: "PATCH", json: body }),
    onSuccess: () => void qc.invalidateQueries(),
  });
  const dismiss = (id: string) => {
    try {
      localStorage.setItem(RESTING_SEEN + id, "1");
    } catch {
      /* storage blocked: shown again next time */
    }
    setDismissed((ids) => [...ids, id]);
  };
  const ask = d.plan.ask_outcome ?? [];
  const resting = (d.plan.resting ?? []).filter((r) => !dismissed.includes(r.target_id) && !seen(r.target_id));
  const waiting = d.plan.maintenance_waiting;
  if (!ask.length && !resting.length && !waiting) return null;
  return (
    <section className="home-notices" aria-label="Exams">
      {ask.map((a) => (
        <div key={a.target_id} className="notice small">
          How did <strong>{a.target}</strong> in {a.course_title} go?
          <div className="home-notice-actions">
            <button type="button" className="btn small" disabled={change.isPending} onClick={() => change.mutate({ id: a.target_id, body: { status: "passed" } })}>
              Passed
            </button>
            <button type="button" className="btn small" disabled={change.isPending} onClick={() => change.mutate({ id: a.target_id, body: { status: "failed" } })}>
              Not passed
            </button>
            <Link to={`/courses/${a.course_id}?tab=targets`} className="btn small">
              The date moved
            </Link>
          </div>
        </div>
      ))}
      {resting.map((r) => (
        <div key={r.target_id} className="notice small">
          <strong>
            {r.course_title} · {r.target} passed.
          </strong>{" "}
          You learnt it only for this exam, so the reviews of its {plural(r.concepts, "concept")} stop here. Your notes, answers and
          grades stay.
          <div className="home-notice-actions">
            <button
              type="button"
              className="btn small"
              disabled={change.isPending}
              onClick={() => change.mutate({ id: r.target_id, body: { goal: "long_term" } }, { onSuccess: () => dismiss(r.target_id) })}
            >
              Keep it in memory instead
            </button>
            <button type="button" className="btn small" onClick={() => dismiss(r.target_id)}>
              OK
            </button>
          </div>
        </div>
      ))}
      {waiting && (
        <p className="home-quiet small">
          {waiting.status === "at_risk"
            ? `Reviews of passed exams wait while an exam is at risk (${waiting.count} due).`
            : `Fewer reviews of passed exams while an exam is tight (${waiting.count} wait).`}{" "}
          They stay in <Link to="/review">Review</Link> whenever you want them.
        </p>
      )}
      {change.error && <ErrorNote error={change.error} />}
    </section>
  );
}

const WEEKDAY = new Intl.DateTimeFormat("en-GB", { weekday: "short", timeZone: "UTC" });

/**
 * The next seven days from today (the strip opens the weekly review), reviews due today, minutes focused, and the
 * exams ahead with their status. Exams are marked in their course's colour (UI direction, 2026-11-27).
 */
function WeekPanel({ d, focus }: { d: Dashboard; focus: FocusSummary | undefined }) {
  const colors = new Map((useCourses().data ?? []).map((c) => [c.id, c.color]));
  const days = nextDays(7);
  const ahead = d.plan.targets.filter((t) => t.days_left >= 0).sort((x, y) => x.days_left - y.days_left);
  const due = useDueCount();
  return (
    <section className="home-week" aria-labelledby="home-week-title">
      <h2 id="home-week-title" className="home-h">
        This week
      </h2>
      {/* The strip opens the weekly review, Today's second view. */}
      <Link to="/week" className="home-strip-link" aria-label="Weekly review">
      <ol className="home-strip">
        {days.map((day, i) => {
          const dates = d.plan.targets.filter((t) => t.due_date.slice(0, 10) === day);
          const label = `${shortDay(day)}${dates.length ? `: ${dates.map((t) => `${t.target}, ${t.course_title}`).join("; ")}` : ""}`;
          return (
            <li key={day} className={i === 0 ? "today" : undefined} aria-label={label} title={label}>
              <span className="home-strip-wd" aria-hidden="true">
                {WEEKDAY.format(new Date(`${day}T00:00:00Z`)).slice(0, 2)}
              </span>
              <span className="home-strip-d" aria-hidden="true">
                {Number(day.slice(8, 10))}
              </span>
              <span className="home-strip-dot" aria-hidden="true">
                {dates.slice(0, 2).map((t) => (
                  <span key={t.target_id} className={`course-dot ${cc(colors.get(t.course_id))}`} />
                ))}
              </span>
            </li>
          );
        })}
      </ol>
      </Link>
      <ul className="home-rows">
        <li>
          <Link to="/review">Reviews today</Link>
          <span className="muted">{due}</span>
        </li>
        <li>
          <Link to="/focus">Focused this week</Link>
          <span className="muted">{focus ? `${focus.week_minutes} min` : "–"}</span>
        </li>
      </ul>
      {ahead.length > 0 && (
        <>
          <h3 className="home-h home-week-sub">Exams</h3>
          <ul className="home-rows home-exams">
            {ahead.slice(0, 4).map((t) => (
              <li key={t.target_id}>
                <span className="home-exam">
                  <CourseDot color={colors.get(t.course_id)} />
                  <Link to={`/exams/${t.target_id}`}>
                    <span className="home-exam-what">
                      {t.target} · {when(t)}
                    </span>
                    <span className="muted small home-exam-course">{t.course_title}</span>
                  </Link>
                </span>
                <Status t={t} />
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

const DETAIL_KEY = "rs.home.detail";

/** "Today in detail": open unless the learner hid it (remembered on this device); mounted only when open. */
function Detail({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(() => {
    try {
      return localStorage.getItem(DETAIL_KEY) !== "hidden";
    } catch {
      return true;
    }
  });
  const toggle = () => {
    const now = !open;
    setOpen(now);
    try {
      localStorage.setItem(DETAIL_KEY, now ? "open" : "hidden");
    } catch {
      /* storage blocked: not remembered */
    }
  };
  return (
    <section className="home-detail" aria-labelledby="home-detail-title">
      <div className="home-detail-head">
        <h2 id="home-detail-title">Today in detail</h2>
        <button type="button" className="btn ghost small" aria-expanded={open} aria-controls="home-detail-body" onClick={toggle}>
          {open ? "Hide" : "Show"}
        </button>
      </div>
      {open && (
        <div id="home-detail-body" className="home-detail-body">
          {children}
        </div>
      )}
    </section>
  );
}

function PlanCard({ d }: { d: Dashboard }) {
  return (
    <Card title="Full plan" meta={`${d.plan.planned_minutes} of ${d.plan.available_minutes} min`}>
      {d.plan.message && <p className="notice small" style={{ marginBottom: 12 }}>{d.plan.message}</p>}
      {d.plan.focus && (
        <p className="notice small" style={{ marginBottom: 12 }}>
          {d.plan.focus.message}
        </p>
      )}
      {d.plan.interests && !d.plan.focus && (
        <p className="notice small muted" style={{ marginBottom: 12 }}>
          {d.plan.interests.message} <Link to="/settings">Change in Settings</Link>
        </p>
      )}
      {d.plan.items.length === 0 ? (
        !d.plan.message && <p className="muted">You're caught up. Continue a topic or browse your library.</p>
      ) : (
        <ul className="list">
          {d.plan.items.map((item) => (
            <li key={`${item.category}-${item.concept_id}`} className="plan-item">
              <span className={CATEGORY_TONE[item.category]}>{item.category}</span>
              <div>
                <div className="row">
                  <Link to={`/concepts/${item.concept_id}`} style={{ fontWeight: 600 }}>
                    {item.term}
                  </Link>
                  <StudyChip status={item.study_status} />
                  {item.focus ? (
                    <span className="chip solid">Focus</span>
                  ) : (
                    item.course_kind === "interest" && <span className="chip">Interest</span>
                  )}
                </div>
                <div className="why">
                  {item.course_title}
                  {item.target && ` · ${item.target}`} — {item.why_selected}
                </div>
                {item.sections.length > 0 && (
                  <div className="tiny muted">{item.sections.map((s) => `${s.filename} ${s.citation_label}`).join(" · ")}</div>
                )}
              </div>
              <div className="plan-side">
                <span className="muted small">
                  {item.estimated_minutes} min{item.depth === "quick" ? " · quick check" : ""}
                </span>
                <StartFocus courseId={item.course_id} course={item.course_title} />
              </div>
            </li>
          ))}
        </ul>
      )}
      <WhyLinks d={d} />
      {d.plan.note && (
        <p className="tiny muted" style={{ marginTop: 12 }}>
          {d.plan.note}
        </p>
      )}
    </Card>
  );
}

/** One quiet "Why?" per exam that today's plan works towards. */
function WhyLinks({ d }: { d: Dashboard }) {
  const exams: TargetCapacity[] = [];
  for (const item of d.plan.items) {
    const exam = examFor(d, item);
    if (exam && !exams.some((e) => e.target_id === exam.target_id)) exams.push(exam);
  }
  if (exams.length === 0) return null;
  return (
    <p className="tiny muted" style={{ marginTop: 12 }}>
      Why this plan:{" "}
      {exams.map((e, i) => (
        <span key={e.target_id}>
          {i > 0 && " · "}
          <Link to={`/exams/${e.target_id}#why`}>
            {e.target}, {e.course_title}
          </Link>
        </span>
      ))}
    </p>
  );
}

function ExamsCard({ targets }: { targets: TargetCapacity[] }) {
  return (
    <Card title="Exams and midterms" action={<Link to="/exams" className="small">All</Link>}>
      {targets.length === 0 ? (
        <p className="muted small">No dates yet. Your assistant adds them when you plan a course.</p>
      ) : (
        <ul className="list">
          {targets.map((t) => (
            <li key={t.target_id} className="stack" style={{ gap: 4 }}>
              <div className="row" style={{ justifyContent: "space-between" }}>
                <Link to={`/courses/${t.course_id}?tab=targets`} style={{ fontWeight: 600 }}>
                  {t.course_title}
                </Link>
                <Status t={t} />
              </div>
              <div className="small muted">
                {t.target} · {when(t)} · {plural(t.concepts_in_scope, "concept")}
              </div>
              <div className="small">{t.message}</div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/** Somebody else can set, or set, this account's password: above everything, also when "Today in detail" is hidden. */
function AccountAttention({ items }: { items: AttentionItem[] }) {
  if (items.length === 0) return null;
  return (
    <section className="home-notices" aria-label="Your account">
      {items.map((a) => (
        <div key={a.id} className="notice warn small">
          <p>
            <Link to={attentionLink(a)} style={{ fontWeight: 600 }}>
              {a.title}
            </Link>
          </p>
          {a.text && <p>{a.text}</p>}
        </div>
      ))}
    </section>
  );
}

function AttentionCard({ items }: { items: AttentionItem[] }) {
  return (
    <Card title="Needs attention">
      {items.length === 0 ? (
        <p className="muted small">Nothing needs you right now.</p>
      ) : (
        <ul className="list">
          {items.map((a, i) => (
            <li key={`${a.kind}-${a.id ?? i}`}>
              <Link to={attentionLink(a)} style={{ fontWeight: 600 }}>
                {a.title}
              </Link>
              {a.text && <div className="small muted">{a.text}</div>}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

const HOLDS = [
  ["courses", "course", "/courses"],
  ["sources", "material", "/library"],
  ["concepts", "concept", "/courses"],
  ["notes", "note", "/notes"],
  ["answers", "answer", "/history"],
  ["simulations", "simulation", "/simulations"],
] as const;

function Holds({ counts }: { counts: Dashboard["counts"] }) {
  return (
    <p className="home-holds small muted">
      What RecallSpring holds:{" "}
      {HOLDS.map(([k, word, to], i) => (
        <span key={k}>
          {i > 0 && " · "}
          <Link to={to}>{plural(counts[k], word)}</Link>
        </span>
      ))}
    </p>
  );
}

const CONNECT_LATER_KEY = "rs-connect-later";

/** After the first steps were skipped (2026-12-10): one quiet line until a chosen assistant first connects. */
function ConnectAssistantNote({ userId }: { userId: string }) {
  const assistants = useAssistants();
  const [hidden, setHidden] = useState(() => {
    try {
      return window.localStorage.getItem(CONNECT_LATER_KEY) === userId;
    } catch {
      return false;
    }
  });
  if (hidden || !assistants.data || assistants.data.items.some((i) => i.connected)) return null;
  return (
    <p className="home-quiet small" role="note">
      Connect your assistant: RecallSpring works best with one. <Link to="/welcome">Connect</Link>
      {" · "}
      <button
        type="button"
        className="link-button"
        onClick={() => {
          setHidden(true);
          try {
            window.localStorage.setItem(CONNECT_LATER_KEY, userId);
          } catch {
            // Private windows may refuse storage: hidden for this visit only.
          }
        }}
      >
        Not now
      </button>
    </p>
  );
}

/*
 * Getting started (2026-12-21, X5): until the learner has studied anything, Today is the greeting and one next step,
 * from what is true (connected, a course, material). Everything else appears once it is first needed; "Show everything"
 * turns this off for good in this browser.
 */
const GETTING_STARTED_OFF = "rs-getting-started-off";
export const PLAN_PROMPT = "Plan my semester with RecallSpring. My courses are … and my midterms and exams are on …";

/** Anything of the learner's own learning: then Today is the normal one. */
export function hasStarted(d: Dashboard): boolean {
  const c = d.counts;
  return c.answers + c.notes + c.grades + c.simulations + (c.facts ?? 0) > 0 || d.plan.items.length > 0;
}

type Step = "connect" | "course" | "material" | "study";

/** The steps for this learner and the one they are on. */
export function gettingStartedStep(d: Dashboard, withAssistant: boolean, connected: boolean): { steps: Step[]; now: Step } {
  const steps: Step[] = withAssistant ? ["connect", "course", "material", "study"] : ["course", "material", "study"];
  const now: Step =
    withAssistant && !connected ? "connect" : d.counts.courses === 0 ? "course" : d.counts.sources + d.counts.concepts === 0 ? "material" : "study";
  return { steps, now };
}

function readOff(userId: string): boolean {
  try {
    return window.localStorage.getItem(GETTING_STARTED_OFF) === userId;
  } catch {
    return false;
  }
}

function chosenKeys(user: User): AssistantKey[] {
  return user.assistant === "mix" ? (user.assistant_mix ?? []) : user.assistant ? [user.assistant] : [];
}

function GettingStarted({ d, user, onShowAll }: { d: Dashboard; user: User; onShowAll: () => void }) {
  const assistants = useAssistants(true);
  const a = useAssistant();
  const courses = useCourses();
  const navigate = useNavigate();
  const [how, setHow] = useState(false);
  const items = assistants.data?.items ?? [];
  const chosen = chosenKeys(user);
  const connected = items.some((i) => i.connected);
  const { steps, now } = gettingStartedStep(d, chosen.length > 0 || connected, connected);
  const toConnect = chosen.find((k) => !items.find((i) => i.key === k)?.connected) ?? chosen[0] ?? null;
  const words = assistantWords(now === "connect" ? toConnect : (a.key ?? chosen[0] ?? null)); // a mix names its first
  const course = (courses.data ?? []).find((c) => c.kind !== "interest") ?? courses.data?.[0];
  const newCourse = () => navigate("/courses", { state: { newCourse: true } });
  const at = steps.indexOf(now);
  return (
    <section className="getting-started" aria-labelledby="gs-title">
      <p className="gs-progress">
        Getting started · {at + 1} of {steps.length}
        <span className="gs-dots" aria-hidden="true">
          {steps.map((s, i) => (
            <span key={s} className={i < at ? "done" : i === at ? "now" : ""} />
          ))}
        </span>
      </p>
      <div className="gs-card">
        {now === "connect" && toConnect && <ConnectStep assistant={toConnect} words={words} />}
        {now === "course" &&
          (words.key ? (
            <>
              <h2 id="gs-title">Plan your semester {words.where}</h2>
              <p>{firstCourseHint(words)}</p>
              <div className="gs-copy">
                <code>{PLAN_PROMPT}</code>
                <CopyButton text={PLAN_PROMPT} />
              </div>
            </>
          ) : (
            <>
              <h2 id="gs-title">Add your first course</h2>
              <p>A university course with its exams, or a personal interest. Its material and dates come next.</p>
              <button type="button" className="btn primary" onClick={newCourse}>
                New course
              </button>
            </>
          ))}
        {now === "material" && (
          <>
            <h2 id="gs-title">Add your material{d.counts.courses === 1 && course ? ` to ${course.title}` : ""}</h2>
            <p>
              Slides, notes, recordings or a whole folder.{" "}
              {words.key ? `${words.Name} teaches from it and cites it; you can also ask ${words.name} to import it.` : "Everything you study starts from it."}
            </p>
            <Upload compact courseId={d.counts.courses === 1 ? course?.id : undefined} />
          </>
        )}
        {now === "study" && course && (
          <>
            <h2 id="gs-title">Start studying {course.title}</h2>
            <p>
              {words.key ? (
                <>
                  {continueHint(words, course.title)} {words.Name} explains the first topic from your material, then asks you about it.
                </>
              ) : (
                <>
                  Open <Link to={`/courses/${course.id}`}>{course.title}</Link> to read your material and write your first note. An assistant can
                  explain it and ask you about it: <Link to="/welcome">connect one</Link> any time.
                </>
              )}
            </p>
          </>
        )}
      </div>
      <p className="gs-foot small">
        {(now === "connect" || now === "course") && words.key && (
          <button type="button" className="link-button" onClick={newCourse}>
            Add a course yourself
          </button>
        )}
        {now === "course" && !words.key && <Link to="/welcome">Studying with an assistant? Connect one</Link>}
        <button type="button" className="link-button" onClick={() => setHow(true)}>
          How it works (1 min)
        </button>
        <button type="button" className="link-button" onClick={onShowAll}>
          Show everything
        </button>
      </p>
      <Modal open={how} title="How you learn here" onClose={() => setHow(false)} wide>
        <p className="muted">Your assistant teaches; RecallSpring remembers. Four steps, the same for every course.</p>
        <HowItWorks />
      </Modal>
    </section>
  );
}

/** Connect the chosen assistant: on a server its address and sign-in, on this computer the welcome's one command. */
function ConnectStep({ assistant, words }: { assistant: AssistantKey; words: AssistantWords }) {
  const connector = useConnectorPoll(true);
  const c = connector.data;
  return (
    <>
      <h2 id="gs-title">Connect {words.name}</h2>
      <p>Once. Then you study {words.where} as usual, and everything it saves appears here.</p>
      {c?.remote_url ? (
        <RemoteSteps client={assistant} c={c} auto />
      ) : (
        <Link to="/welcome" className="btn primary">
          Connect {words.name}
        </Link>
      )}
    </>
  );
}

export function HomePage() {
  const q = useDashboard();
  const a = useAssistant();
  const focus = useFocusSummary();
  const session = useSession().data?.user;
  const name = session?.greeting_name;
  const chosen = !!session?.assistant; // several assistants on purpose (a mix) is a choice too
  const [showAll, setShowAll] = useState(() => (session ? readOff(session.id) : false));
  const showEverything = () => {
    setShowAll(true);
    try {
      if (session) window.localStorage.setItem(GETTING_STARTED_OFF, session.id);
    } catch {
      // Private windows may refuse storage: the full Today for this visit only.
    }
  };
  return (
    <div className="page">
      <Async
        q={q}
        lines={6}
        head={
          <header className="home-hello">
            <p className="home-date">{longToday()}</p>
            <h1 className="home-greeting">{greeting(new Date().getHours(), name)}</h1>
          </header>
        }
      >
        {(d) => {
          const started = d.counts.courses > 0;
          const next = d.plan.items[0];
          const account = d.attention.filter((i) => i.kind === "account");
          const attention = d.attention.filter((i) => i.kind !== "account");
          if (session && !showAll && !readOff(session.id) && !hasStarted(d)) {
            return (
              <div className="home-top single">
                <header className="home-hello">
                  <p className="home-date">{longToday()}</p>
                  <h1 className="home-greeting">{greeting(new Date().getHours(), name)}</h1>
                  <AccountAttention items={account} />
                  {d.message && <ServerMessageNotice key={d.message.id} m={d.message} />}
                  <WaitingForOk />
                  <GettingStarted d={d} user={session} onShowAll={showEverything} />
                  {attention.length > 0 && <AttentionCard items={attention} />}
                </header>
              </div>
            );
          }
          return (
            <>
              <div className={started ? "home-top" : "home-top single"}>
                <header className="home-hello">
                  <p className="home-date">{longToday()}</p>
                  <h1 className="home-greeting">{examGreeting(d.plan.targets, new Date(), name) ?? greeting(new Date().getHours(), name)}</h1>
                  <AccountAttention items={account} />
                  {d.message && <ServerMessageNotice key={d.message.id} m={d.message} />}
                  {started && <ExamToday d={d} />}
                  {started && !next && <p className="home-sentence">{todaySentence(d)}</p>}
                  {a.key === null && !chosen && started && (
                    <p className="home-quiet small">
                      Which assistant do you study with? <Link to="/welcome">Choose it</Link>
                    </p>
                  )}
                  {chosen && session && <ConnectAssistantNote userId={session.id} />}
                  {started && next && (
                    <TodayHero d={d} focused={focus.data?.today.minutes ?? 0}>
                      <NextStep item={next} a={a} secondary={warmUpOffered(d)} />
                    </TodayHero>
                  )}
                  <WaitingForOk />
                  {started && <WaitingForGrade />}
                  {started && <TodayPlan items={d.plan.items.slice(0, 5)} />}
                  {started && <ExamNotices d={d} />}
                </header>
                {started && <WeekPanel d={d} focus={focus.data} />}
              </div>

              {!started && <Empty title="Add your first course">{firstCourseHint(a)}</Empty>}

              <Detail>
                {started && (
                  <div className="home-detail-split">
                    <PlanCard d={d} />
                    <ExamsCard targets={d.plan.targets} />
                  </div>
                )}
                <div className={attention.length ? "grid cols-3" : "grid cols-2"}>
                  {/* Only when something needs attention (2026-12-21); on phones only this card stays. */}
                  {attention.length > 0 && (
                    <div className="home-attn">
                      <AttentionCard items={attention} />
                    </div>
                  )}
                  <Card title="Recent activity" action={<Link to="/history" className="small">All</Link>}>
                    <EventList rows={d.recent.filter((r) => r.type !== "profile.changed").slice(0, 4)} compact />
                  </Card>
                  <Card title="Add material">
                    <Upload compact />
                  </Card>
                </div>
                <Holds counts={d.counts} />
              </Detail>
            </>
          );
        }}
      </Async>
    </div>
  );
}

/** Starts a Pomodoro focus block for this item's course at once and shows only the timer. */
function StartFocus({ courseId, course }: { courseId: string; course: string }) {
  const p = usePomodoro();
  const busy = p.run.status === "running" && p.run.phase === "focus" && p.run.courseId === courseId;
  return (
    <button
      type="button"
      className="btn small"
      aria-label={busy ? `Show the focus timer for ${course}` : `Start focus on ${course}`}
      onClick={() => p.startFocus(courseId)}
    >
      {busy ? "Show focus" : "Start focus"}
    </button>
  );
}
