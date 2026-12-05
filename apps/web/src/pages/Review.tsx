import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router";
import { get, request } from "../api";
import { Async, Empty, ErrorNote, HeadLoading, PageHead } from "../components/ui";
import { dateLabel, daysFromToday, nextDays, plural, relativeDay, shortDay, timeOnly } from "../format";
import { courseTitles, keys, useCourses, useFactsDue, useReviews } from "../queries";
import type { CourseColor, FactsDue, OpenReviewRun, ReviewItem } from "../types";
import { factsWords } from "./Facts";
import { CourseDot, cc } from "../components/organise";
import { StudyIn } from "../components/StudyIn";
import { WaitingForGrade } from "../components/WaitingForGrade";

function Row({ item, course }: { item: ReviewItem; course: string }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const defer = useMutation({
    mutationFn: (days: number) =>
      request<ReviewItem>(`/reviews/${item.concept_id}/defer`, { method: "POST", json: { days, reason: "Snoozed in the web app" } }),
    onSuccess: () => {
      setOpen(false);
      void qc.invalidateQueries({ queryKey: keys.reviews });
      void qc.invalidateQueries({ queryKey: keys.dashboard });
      void qc.invalidateQueries({ queryKey: ["courses"] });
    },
  });
  return (
    <li className="stack" style={{ gap: 6 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <Link to={`/concepts/${item.concept_id}`} style={{ fontWeight: 600 }}>
            {item.term}
          </Link>
          {course && <span className="muted small"> · {course}</span>}
        </div>
        <div className="row">
          <span className="small muted">
            {dateLabel(item.due_at)} ({relativeDay(item.due_at)})
          </span>
          {item.is_due && (
            <button type="button" className="btn small" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
              Snooze
            </button>
          )}
        </div>
      </div>
      {item.due_reason.message && <div className="small muted">{item.due_reason.message}</div>}
      {open && (
        <div className="row" role="group" aria-label={`Snooze ${item.term}`}>
          <span className="small">Snooze for</span>
          {[1, 3, 7].map((d) => (
            <button key={d} type="button" className="btn small" disabled={defer.isPending} onClick={() => defer.mutate(d)}>
              {plural(d, "day")}
            </button>
          ))}
          <span className="tiny muted">Snoozing is recorded; skipped reviews simply stay due.</span>
        </div>
      )}
      {defer.error && <ErrorNote error={defer.error} />}
    </li>
  );
}

const DAYS = 14;
const COURSE_STORE = "rs-review-next-course";

function dayIndex(i: ReviewItem): number {
  return i.is_due ? 0 : Math.min(DAYS - 1, Math.max(1, daysFromToday(i.due_at)));
}

function dayName(d: number, date: string): string {
  return d === 0 ? "Today" : d === 1 ? "Tomorrow" : `${shortDay(date)} · in ${d} days`;
}

/** "Cell Biology 3, Organic Chemistry 1" for one day. */
function perCourse(list: ReviewItem[], titles: Record<string, string>): string {
  const n = new Map<string, number>();
  for (const i of list) n.set(i.course_id, (n.get(i.course_id) ?? 0) + 1);
  return [...n.entries()].map(([c, k]) => `${titles[c] ?? "Course"} ${k}`).join(", ");
}

/**
 * Next 14 days (2026-11-28): bars per day with a tip on hover or focus (how many, by course), a course filter, and the
 * concepts grouped by day in folds, Tomorrow open. Clicking a bar opens that day's fold.
 */
function NextDays({
  items,
  titles,
  colors,
}: {
  items: ReviewItem[];
  titles: Record<string, string>;
  colors: Map<string, CourseColor | null>;
}) {
  const dates = nextDays(DAYS);
  const inPlan = [...new Set(items.filter((i) => !i.is_due).map((i) => i.course_id))];
  const [course, setCourseState] = useState<string>(() => {
    try {
      return localStorage.getItem(COURSE_STORE) ?? "all";
    } catch {
      return "all";
    }
  });
  const chosen = course !== "all" && inPlan.includes(course) ? course : "all";
  const setCourse = (c: string) => {
    setCourseState(c);
    setPicked(null);
    try {
      localStorage.setItem(COURSE_STORE, c);
    } catch {
      /* only a convenience */
    }
  };
  const shown = items.filter((i) => chosen === "all" || i.course_id === chosen);
  const byDay = Array.from({ length: DAYS }, () => [] as ReviewItem[]);
  for (const i of shown) byDay[dayIndex(i)]!.push(i);
  const firstDay = byDay.findIndex((list, d) => d > 0 && list.length > 0);
  const [open, setOpen] = useState<Set<number>>(() => new Set([firstDay > 0 ? firstDay : 1]));
  const [tip, setTip] = useState<number | null>(null);
  // the day opened from its bar (2026-11-28): only that day open, its bar marked until it is closed
  const [picked, setPicked] = useState<number | null>(null);
  const touch = useRef(false);
  const tipTimer = useRef<number | undefined>(undefined);
  const folds = useRef<Record<number, HTMLDetailsElement | null>>({});
  const max = Math.max(1, ...byDay.map((l) => l.length));
  const toggle = (d: number, on: boolean) => {
    if (!on && d === picked) setPicked(null);
    setOpen((prev) => {
      const next = new Set(prev);
      if (on) next.add(d);
      else next.delete(d);
      return next;
    });
  };
  const pick = (d: number) => {
    if (touch.current) {
      // a phone has no pointing: a tap shows the tip for a moment, as well as opening the day
      setTip(d);
      window.clearTimeout(tipTimer.current);
      tipTimer.current = window.setTimeout(() => setTip(null), 2500);
    }
    if (d === 0) {
      // today's reviews are the courses on the left (above on a phone)
      document.querySelector(".review-now")?.scrollIntoView?.({ block: "start", behavior: "smooth" });
      return;
    }
    setPicked(d);
    setOpen(new Set([d]));
    requestAnimationFrame(() => folds.current[d]?.scrollIntoView?.({ block: "nearest", behavior: "smooth" }));
  };
  const tipText = (d: number) => {
    const list = byDay[d]!;
    const head = `${d === 0 ? "Today" : d === 1 ? `Tomorrow, ${shortDay(dates[d]!)}` : shortDay(dates[d]!)}: ${
      list.length ? plural(list.length, "review") : "no reviews"
    }`;
    return chosen === "all" && new Set(list.map((i) => i.course_id)).size > 1 ? `${head} (${perCourse(list, titles)})` : head;
  };
  const upcoming = byDay.slice(1).reduce((n, l) => n + l.length, 0);
  return (
    <>
      {inPlan.length > 1 && (
        <label className="review-next-filter small">
          <span className="sr-only">Course</span>
          <select value={chosen} onChange={(e) => setCourse(e.target.value)} aria-label="Show the next days for">
            <option value="all">All courses</option>
            {inPlan.map((c) => (
              <option key={c} value={c}>
                {titles[c] ?? "Course"}
              </option>
            ))}
          </select>
        </label>
      )}
      <div className="review-days" role="group" aria-label="Reviews per day, the next 14 days">
        {byDay.map((list, d) => {
          const h = list.length ? Math.max(4, Math.round((list.length / max) * 44)) : 2;
          return (
            <button
              key={d}
              type="button"
              className={`review-day${d === 0 ? " today" : list.length ? " on" : ""}${picked === d ? " picked" : ""}`}
              aria-label={tipText(d)}
              aria-pressed={d === 0 ? undefined : picked === d}
              disabled={list.length === 0}
              onPointerDown={(e) => {
                touch.current = e.pointerType === "touch";
              }}
              onMouseEnter={() => {
                if (!touch.current) setTip(d);
              }}
              onMouseLeave={() => {
                if (!touch.current) setTip(null);
              }}
              onFocus={() => setTip(d)}
              onBlur={() => setTip(null)}
              onClick={() => pick(d)}
            >
              <span className="review-day-bar" style={{ height: h }} />
              {tip === d && (
                <span className={`review-day-tip${d < 3 ? " start" : d > DAYS - 4 ? " end" : ""}`} role="tooltip" aria-hidden="true">
                  {tipText(d)}
                </span>
              )}
            </button>
          );
        })}
      </div>
      <p className="tiny muted review-days-note">Today highlighted · point at or tap a day to see how many · the dates follow your grades</p>
      {upcoming === 0 ? (
        <p className="small muted">Nothing else in the next 14 days.</p>
      ) : (
        <div className="review-next-days">
          {byDay.map((list, d) =>
            d === 0 || list.length === 0 ? null : (
              <details
                key={d}
                ref={(el) => {
                  folds.current[d] = el;
                }}
                className="review-next-day"
                open={open.has(d)}
                onToggle={(e) => toggle(d, (e.currentTarget as HTMLDetailsElement).open)}
              >
                <summary>
                  <span className="review-next-day-name">{dayName(d, dates[d]!)}</span>
                  <span className="review-next-day-dots" aria-hidden="true">
                    {[...new Set(list.map((i) => i.course_id))].map((c) => (
                      <CourseDot key={c} color={colors.get(c)} />
                    ))}
                  </span>
                  <span className="muted small">{list.length}</span>
                </summary>
                <ul className="list review-next-list">
                  {list.map((i) => (
                    <li key={i.concept_id}>
                      <div className="review-next-term">
                        <CourseDot color={colors.get(i.course_id)} />
                        <Link to={`/concepts/${i.concept_id}`}>{i.term}</Link>
                        {chosen === "all" && <span className="muted small"> · {titles[i.course_id] ?? ""}</span>}
                      </div>
                      {i.due_reason.message && <div className="small muted">{i.due_reason.message}</div>}
                    </li>
                  ))}
                </ul>
              </details>
            ),
          )}
        </div>
      )}
    </>
  );
}

/** "2 overdue · 4 today" for one course's due concepts. */
export function dueWords(list: ReviewItem[]): string {
  const overdue = list.filter((i) => daysFromToday(i.due_at) < 0).length;
  const today = list.length - overdue;
  return [overdue ? `${overdue} overdue` : "", today ? `${today} today` : ""].filter(Boolean).join(" · ");
}

/** The learner's open Review now runs (2026-11-28): Continue review where they left off. */
export function useOpenReviewRuns() {
  return useQuery({ queryKey: keys.reviewRuns, queryFn: () => get<{ items: OpenReviewRun[] }>("/reviews/runs") });
}

function ContinueRun({ run, main }: { run: OpenReviewRun; main: boolean }) {
  const at = (run.next_position ?? 0) + 1;
  return (
    <>
      <Link to={`/review/now/${run.course_id}`} className={main ? "btn small primary" : "btn small"}>
        Continue review · {at} of {run.total}
      </Link>
      <span className="tiny muted review-run-progress">
        Started {timeOnly(run.started_at)} · {run.answered} of {run.total} answered
      </span>
    </>
  );
}

/**
 * 2026-11-26: the page says what is due, and per course starts the review itself with the learner's assistant.
 * 2026-11-27 (UI direction): one group per course (its colour, "2 overdue · 4 today", Review in…), its concepts folded
 * below with Snooze; the next 14 days sit beside them.
 */
type FactsToday = FactsDue["items"][number];

/** Facts (ADR-015): one more line under a course's concepts, or the only line of a course with just facts due. */
function FactsLine({ f }: { f: FactsToday }) {
  return (
    <div className="review-facts">
      <span>
        <b>Facts</b>
        {factsWords(f).slice("Facts".length)}
      </span>
      <Link to={`/review/facts/${f.course_id}`} className="btn small">
        Learn facts
      </Link>
    </div>
  );
}

function DueNow({
  due,
  facts,
  titles,
  colors,
}: {
  due: Map<string, ReviewItem[]>;
  facts: Map<string, FactsToday>;
  titles: Record<string, string>;
  colors: Map<string, CourseColor | null>;
}) {
  const runs = new Map((useOpenReviewRuns().data?.items ?? []).map((r) => [r.course_id, r]));
  // a started review comes first; one whose concepts are no longer due (e.g. snoozed) is still listed to continue
  for (const courseId of runs.keys()) if (!due.has(courseId)) due = new Map([[courseId, []], ...due]);
  // a course with only facts for today is listed too, after the others
  for (const courseId of facts.keys()) if (!due.has(courseId)) due = new Map([...due, [courseId, []]]);
  // A started review first, then the most overdue course: only the first card's button is primary (2026-12-05).
  const overdue = (list: ReviewItem[]) => list.filter((i) => daysFromToday(i.due_at) < 0).length;
  const order = [...due.entries()].sort(
    ([a, x], [b, y]) => Number(runs.has(b)) - Number(runs.has(a)) || overdue(y) - overdue(x) || y.length - x.length,
  );
  return (
    <section className="review-now" aria-labelledby="review-now-title">
      <h2 id="review-now-title" className="sr-only">
        Due now
      </h2>
      {due.size === 0 ? (
        <p className="muted">Nothing is due now. The next reviews are listed beside this.</p>
      ) : (
        <ul className="review-courses">
          {order.map(([courseId, list], index) => {
            const title = titles[courseId] ?? "Course";
            const run = runs.get(courseId);
            const f = facts.get(courseId);
            const concepts = list.length > 0 || !!run;
            return (
              <li key={courseId} className={`review-course ${cc(colors.get(courseId))}`}>
                <div className="review-course-head">
                  <CourseDot color={colors.get(courseId)} />
                  <span className="review-course-name">{title}</span>
                  <span className="muted small review-course-count">{concepts ? dueWords(list) : "no concepts due"}</span>
                </div>
                {concepts && <div className="review-course-actions">
                  {run ? (
                    <ContinueRun run={run} main={index === 0} />
                  ) : (
                    <Link to={`/review/now/${courseId}`} className={index === 0 ? "btn small primary" : "btn small"}>
                      Review now
                    </Link>
                  )}
                  <StudyIn course={{ id: courseId, title }} review={{}} />
                </div>}
                {list.length > 0 && <details className="review-fold">
                  <summary className="small muted">{plural(list.length, "concept")}</summary>
                  <ul className="list review-concepts">
                    {list.map((i) => (
                      <Row key={i.concept_id} item={i} course="" />
                    ))}
                  </ul>
                </details>}
                {f && <FactsLine f={f} />}
              </li>
            );
          })}
        </ul>
      )}
      <p className="tiny muted">
        Review now asks the questions you saved before, here, from memory; Review in… has your assistant ask new ones. The
        next date follows the grade.
        {facts.size > 0 && " Facts are things to learn by heart: you write the answer, it is checked here, no assistant needed."}
      </p>
    </section>
  );
}

export function ReviewPage() {
  const q = useReviews();
  const factsDue = useFactsDue();
  const facts = new Map((factsDue.data?.items ?? []).map((f) => [f.course_id, f]));
  const factCount = [...facts.values()].reduce((n, f) => n + f.due + f.new_today, 0);
  const courses = useCourses();
  const titles = courseTitles(courses.data);
  const colors = new Map((courses.data ?? []).map((c) => [c.id, c.color]));
  return (
    <div className="page">
      <Async q={q} lines={6} head={<HeadLoading title="Review" />}>
        {(data) => {
          const upcoming = data.items.filter((i) => !i.is_due);
          const due = new Map<string, ReviewItem[]>();
          for (const i of [...data.items].sort((a, b) => a.due_at.localeCompare(b.due_at))) {
            if (i.is_due) due.set(i.course_id, [...(due.get(i.course_id) ?? []), i]);
          }
          const total = data.items.length - upcoming.length;
          return (
            <>
              <PageHead
                title="Review"
                sub={
                  total || factCount
                    ? factCount
                      ? `${[total ? plural(total, "concept") : "", plural(factCount, "fact")].filter(Boolean).join(" and ")} for today`
                      : `${total} due`
                    : "Nothing due now"
                }
              />
              {data.items.length === 0 && facts.size === 0 ? (
                <Empty title="You're caught up.">Continue a topic or browse your library.</Empty>
              ) : (
                <div className="review-layout">
                  <DueNow due={due} facts={facts} titles={titles} colors={colors} />
                  <section className="review-next" aria-labelledby="review-next-title">
                    <h2 id="review-next-title" className="review-h">
                      Next 14 days
                    </h2>
                    <NextDays items={data.items} titles={titles} colors={colors} />
                    <WaitingForGrade />
                  </section>
                </div>
              )}
              {data.note && <p className="tiny muted">{data.note}</p>}
            </>
          );
        }}
      </Async>
    </div>
  );
}
