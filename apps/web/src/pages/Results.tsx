import { IconSearch } from "@tabler/icons-react";
import { keepPreviousData, useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { request, search } from "../api";
import { CourseDot } from "../components/organise";
import { Async, Empty, ErrorNote, GradeChip, PageHead } from "../components/ui";
import { GRADE_LABEL, dateLabel, dayHeading, gradeLabel, monthHeading, plural, shortDay } from "../format";
import { isNewGrade, markGradeSeen } from "../grading";
import { useAllAttempts } from "../components/JustGraded";
import { courseTitles, useCourses, useQuiz } from "../queries";
import { markParts, searchTerms } from "../search";
import type { AnswerPage, AttemptRow, CourseColor, QuizComparison, QuizItemView, QuizSummary, SimulationPage } from "../types";
import { QuestionText } from "../components/QuestionText";
import { AnswerDetail } from "./Course";

// Results (UI direction, 2026-11-27): "How did I answer?" Two views: simulations with their versions side by side,
// and every answer with its grade; each answer's feedback opens in place. Both are searched and filtered on the
// server and come a page at a time (2026-11-30), so a semester of results stays findable.

/** One simulation with its retakes: the first version is the benchmark, later ones follow in order. */
interface Family {
  first: QuizSummary;
  versions: QuizSummary[];
}

export function families(quizzes: QuizSummary[]): Family[] {
  const byId = new Map(quizzes.map((q) => [q.id, q]));
  const root = (q: QuizSummary): QuizSummary => {
    let at = q;
    for (let i = 0; at.retake_of && byId.has(at.retake_of) && i < 50; i += 1) at = byId.get(at.retake_of)!;
    return at;
  };
  const groups = new Map<string, QuizSummary[]>();
  for (const q of quizzes) groups.set(root(q).id, [...(groups.get(root(q).id) ?? []), q]);
  return [...groups.entries()]
    .map(([id, list]) => ({ first: byId.get(id)!, versions: list.sort((a, b) => (a.version ?? 1) - (b.version ?? 1)) }))
    .sort((a, b) => b.versions.at(-1)!.created_at.localeCompare(a.versions.at(-1)!.created_at));
}

function score(q: QuizSummary): string {
  if (q.status === "open") return "Not submitted";
  return `${q.earned_points ?? 0}/${q.max_points ?? 0}`;
}

function familyNote(f: Family): string {
  // "23 Nov": the course shows as its colour; its name is read out (UI direction, 2026-11-27)
  const parts = [shortDay(f.first.created_at).replace(/^\S+ /, "")];
  if (f.versions.length > 1) parts.push(plural(f.versions.length, "version"));
  if (f.first.mode === "diagnostic") parts.push("check first");
  if (f.first.status === "open") parts.push("not submitted");
  return parts.join(" · ");
}

function ViewTabs({ tab, base = "/simulations?" }: { tab: "simulations" | "answers"; base?: string }) {
  return (
    <nav className="views" aria-label="Results">
      <Link to={base.replace(/[?&]$/, "")} aria-current={tab === "simulations" ? "page" : undefined} replace={base !== "/simulations?"}>
        Simulations
      </Link>
      <Link to={`${base}view=answers`} aria-current={tab === "answers" ? "page" : undefined} replace={base !== "/simulations?"}>
        Answers
      </Link>
    </nav>
  );
}

export function ResultsPage() {
  const [params] = useSearchParams();
  const tab = params.get("view") === "answers" ? "answers" : "simulations";
  return (
    <div className="page">
      <div className="results-head">
        <PageHead title="Results" />
        <ViewTabs tab={tab} />
      </div>
      {tab === "simulations" ? <Simulations /> : <Answers />}
    </div>
  );
}

/** A course's Results tab: the same two views, for this course only. */
export function CourseResults({ courseId, answers }: { courseId: string; answers: boolean }) {
  return (
    <div className="stack">
      <ViewTabs tab={answers ? "answers" : "simulations"} base="?tab=results&" />
      {answers ? <Answers courseId={courseId} /> : <Simulations courseId={courseId} />}
    </div>
  );
}

// ---------------------------------------------------------------- simulations

const SIM_PAGE = 10;
const ANSWER_PAGE = 20;

/**
 * Filters live in the page address (2026-11-30), so Back and a shared link keep them. The search words (`q`) come
 * after `#`: a browser does not send that part, so they stay out of server and proxy logs (2027-01-01).
 */
function useFilters() {
  const { search: filters, hash } = useLocation();
  const navigate = useNavigate();
  const params = new URLSearchParams(filters);
  const old = params.get("q"); // an address saved before 2027-01-01
  const value = (k: string) => (k === "q" ? (new URLSearchParams(hash.slice(1)).get("q") ?? old) : params.get(k)) ?? "";
  const set = (patch: Record<string, string>) => {
    const next = new URLSearchParams(filters);
    for (const [k, v] of Object.entries({ ...patch, q: "" })) {
      if (v) next.set(k, v);
      else next.delete(k);
    }
    const q = patch.q ?? value("q");
    void navigate({ search: next.toString(), hash: q && new URLSearchParams({ q }).toString() }, { replace: true });
  };
  const move = useRef(set);
  move.current = set;
  useEffect(() => {
    if (old !== null) move.current({});
  }, [old]);
  return { value, set };
}

/** The search field: the address (and the list) follows the typing after a short pause. */
function SearchBox({ value, label, onSearch }: { value: string; label: string; onSearch: (q: string) => void }) {
  const [text, setText] = useState(value);
  const sent = useRef(value);
  const search = useRef(onSearch);
  search.current = onSearch;
  useEffect(() => {
    if (value !== sent.current) {
      sent.current = value;
      setText(value);
    }
  }, [value]);
  useEffect(() => {
    const q = text.trim();
    if (q === sent.current) return;
    const t = setTimeout(() => {
      sent.current = q;
      search.current(q);
    }, 300);
    return () => clearTimeout(t);
  }, [text]);
  return (
    <label className="results-search">
      <IconSearch size={18} stroke={1.75} aria-hidden="true" focusable="false" />
      <input type="search" value={text} placeholder={label} aria-label={label} maxLength={200} onChange={(e) => setText(e.target.value)} />
    </label>
  );
}

/** Text with the query's words marked. */
function Marked({ text, terms }: { text: string; terms: string[] }) {
  return (
    <>
      {markParts(text, terms).map((p, i) => (p.mark ? <mark key={i}>{p.text}</mark> : <span key={i}>{p.text}</span>))}
    </>
  );
}

/** A filter as a chip; on a phone it opens the phone's own picker. */
function FilterChip({ label, value, onChange, children }: { label: string; value: string; onChange: (v: string) => void; children: ReactNode }) {
  return (
    <label className={value ? "field filter-chip set" : "field filter-chip"}>
      <span className="filter-label">{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {children}
      </select>
    </label>
  );
}

/** Active courses first, courses of past semesters below. */
function CourseOptions() {
  const courses = useCourses().data ?? [];
  const active = courses.filter((c) => c.status === "active");
  const past = courses.filter((c) => c.status !== "active");
  return (
    <>
      <option value="">All courses</option>
      {active.map((c) => (
        <option key={c.id} value={c.id}>
          {c.title}
        </option>
      ))}
      {past.length > 0 && (
        <optgroup label="Past semesters">
          {past.map((c) => (
            <option key={c.id} value={c.id}>
              {c.title}
            </option>
          ))}
        </optgroup>
      )}
    </>
  );
}

const WHEN = [
  ["", "All time"],
  ["7d", "Last 7 days"],
  ["30d", "Last 30 days"],
] as const;

function WhenOptions() {
  return (
    <>
      {WHEN.map(([v, label]) => (
        <option key={v} value={v}>
          {label}
        </option>
      ))}
    </>
  );
}

function ShowMore({ shown, total, step, more }: { shown: number; total: number; step: number; more: () => void }) {
  if (shown >= total) return null;
  return (
    <button type="button" className="btn small results-more" onClick={more}>
      Show {Math.min(step, total - shown)} more
    </button>
  );
}

/** "10 of 124", or "3 of 3 match" while searching or filtering. */
function countLine(shown: number, total: number, filtered: boolean): string {
  return `${Math.min(shown, total)} of ${total}${filtered ? " match" : ""}`;
}

function Simulations({ courseId }: { courseId?: string }) {
  const f = useFilters();
  const query = f.value("q");
  const course = courseId ?? f.value("course");
  const kind = f.value("kind");
  const scoreBand = f.value("score");
  const when = f.value("when");
  const filtered = !!(query || (!courseId && course) || kind || scoreBand || when);
  const q = useInfiniteQuery({
    queryKey: ["quizzes", "search", course, query, kind, scoreBand, when],
    queryFn: ({ pageParam }) =>
      search<SimulationPage>("/results/simulations", {
        course_id: course || undefined,
        query: query || undefined,
        kind: kind || undefined,
        score: scoreBand || undefined,
        when: when || undefined,
        offset: pageParam,
        limit: SIM_PAGE,
      }),
    initialPageParam: 0,
    getNextPageParam: (last) => (last.offset + last.limit < last.total ? last.offset + last.limit : undefined),
    placeholderData: keepPreviousData,
  });
  const courses = useCourses();
  const colors = new Map((courses.data ?? []).map((c) => [c.id, c.color]));
  const titles = courseTitles(courses.data);
  const [picked, setPicked] = useState<string | null>(null);
  const terms = searchTerms(query);
  const clear = () => f.set({ q: "", course: "", kind: "", score: "", when: "" });
  return (
    <>
      <div className="results-tools">
        <SearchBox value={query} label="Search simulations" onSearch={(v) => f.set({ q: v })} />
        <div className="results-filters">
          {!courseId && (
            <FilterChip label="Course" value={course} onChange={(v) => f.set({ course: v })}>
              <CourseOptions />
            </FilterChip>
          )}
          <FilterChip label="Kind" value={kind} onChange={(v) => f.set({ kind: v })}>
            <option value="">All kinds</option>
            <option value="practice">Simulations</option>
            <option value="diagnostic">Check first</option>
          </FilterChip>
          <FilterChip label="Score" value={scoreBand} onChange={(v) => f.set({ score: v })}>
            <option value="">Any score</option>
            <option value="low">Under 50 %</option>
            <option value="mid">50–79 %</option>
            <option value="high">80 % or more</option>
          </FilterChip>
          <FilterChip label="When" value={when} onChange={(v) => f.set({ when: v })}>
            <WhenOptions />
          </FilterChip>
          {filtered && (
            <button type="button" className="linklike small filter-clear" onClick={clear}>
              Clear
            </button>
          )}
        </div>
      </div>
      <Async q={q} lines={5}>
        {(data) => {
          const total = data.pages[0]?.total ?? 0;
          const list = families(data.pages.flatMap((p) => p.items));
          const found: Record<string, string> = Object.assign({}, ...data.pages.map((p) => p.matches));
          if (list.length === 0) {
            return filtered ? (
              <p className="muted">
                No simulations match.{" "}
                <button type="button" className="linklike" onClick={clear}>
                  Clear the search and filters
                </button>
              </p>
            ) : (
              <Empty title="No simulations yet">Ask your assistant for a midterm simulation once you have studied the material.</Empty>
            );
          }
          const chosen = list.find((x) => x.first.id === picked) ?? list[0]!;
          return (
            <>
              <div className="results-layout">
                <div className="results-list-col">
                  <ul className="results-list" aria-label="Simulations">
                    {list.map((x, i) => {
                      const month = monthHeading(x.versions.at(-1)!.created_at);
                      const showMonth = i === 0 || monthHeading(list[i - 1]!.versions.at(-1)!.created_at) !== month;
                      return (
                        <li key={x.first.id}>
                          {showMonth && <div className="results-month">{month}</div>}
                          <FamilyRow
                            f={x}
                            color={colors.get(x.first.course_id)}
                            course={titles[x.first.course_id] ?? ""}
                            on={x === chosen}
                            pick={() => setPicked(x.first.id)}
                            terms={terms}
                            match={found[x.first.id]}
                          />
                        </li>
                      );
                    })}
                  </ul>
                  <ShowMore shown={list.length} total={total} step={SIM_PAGE} more={() => void q.fetchNextPage()} />
                  <p className="tiny muted results-count">{countLine(list.length, total, filtered)}</p>
                </div>
                <section className="results-detail" aria-labelledby="results-detail-title">
                  <FamilyDetail f={chosen} terms={terms} />
                </section>
              </div>
              {!courseId && <LatestAnswers />}
            </>
          );
        }}
      </Async>
    </>
  );
}

function FamilyRow({
  f,
  color,
  course,
  on,
  pick,
  terms = [],
  match,
}: {
  f: Family;
  color: CourseColor | null | undefined;
  course: string;
  on: boolean;
  pick: () => void;
  terms?: string[];
  match?: string;
}) {
  const body = (
    <>
      <span className="results-row-what">
        <span className="results-row-title">
          <CourseDot color={color} /> <Marked text={f.first.title} terms={terms} />
        </span>
        <span className="muted small">
          {course && <span className="sr-only">{course}, </span>}
          {familyNote(f)}
          {match && (
            <>
              {" · “"}
              <Marked text={short(match, 70)} terms={terms} />
              {"”"}
            </>
          )}
        </span>
      </span>
      <span className="results-score">{score(f.first)}</span>
    </>
  );
  return (
    <>
      {/* Larger screens: pick it to see its versions beside the list. Phones: open the simulation. */}
      <button type="button" className={on ? "results-row on" : "results-row"} aria-pressed={on} onClick={pick}>
        {body}
      </button>
      <Link to={`/simulations/${f.first.id}`} className="results-row results-row-link">
        {body}
      </Link>
      {f.versions.slice(1).map((v) => (
        <Link key={v.id} to={`/simulations/${v.id}`} className="results-row results-row-link results-version">
          <span className="results-row-what">
            <span>Version {v.version} · seen questions</span>
            <span className="muted small">{v.same_day_practice ? "Practice only · same day" : dateLabel(v.created_at)}</span>
          </span>
          <span className="results-score">{score(v)}</span>
        </Link>
      ))}
    </>
  );
}

/** What the newest version is, in one line (UI direction, 2026-11-27). */
function versionNote(f: Family, c: QuizComparison | null): string {
  const last = f.versions.at(-1)!;
  if (f.first.status === "open") return "Not submitted yet: answer it here or in your assistant's form.";
  if (f.versions.length === 1) {
    return f.first.pending_items ? `${plural(f.first.pending_items, "answer")} still waiting for a grade.` : "One version so far.";
  }
  const scope = c?.versions.at(-1)?.scope;
  const what =
    scope === "not_full" ? `Version ${last.version} has only the questions without full points` : `Version ${last.version} repeats every question`;
  return `${what}; ${last.same_day_practice ? "practice only, not counted in readiness" : "version 1 stays the benchmark"}.`;
}

function FamilyDetail({ f, terms = [] }: { f: Family; terms?: string[] }) {
  const last = f.versions.at(-1)!;
  const q = useQuiz(f.first.id);
  return (
    <>
      <h2 id="results-detail-title" className="results-h">
        {f.first.title}
      </h2>
      <Async q={q} lines={4}>
        {(quiz) => (
          <>
            {last.status === "open" ? (
              // Not submitted: the way to answer it sits next to the line that says so (2026-11-29).
              <div className="row results-detail-open">
                <p className="muted small results-detail-note">{versionNote(f, quiz.comparison ?? null)}</p>
                <Link to={`/simulations/${last.id}`} className="btn small primary">
                  Answer it
                </Link>
              </div>
            ) : (
              <p className="muted small results-detail-note">{versionNote(f, quiz.comparison ?? null)}</p>
            )}
            {quiz.comparison ? (
              <Versions c={quiz.comparison} terms={terms} />
            ) : last.status === "open" ? (
              <QuestionPreview items={quiz.items} />
            ) : (
              <OneVersion items={quiz.items} terms={terms} />
            )}
            {last.status !== "open" && (
              <div className="results-actions">
                {/* Open answers first and primary, Retake beside it (2026-12-05). */}
                <Link to={`/simulations/${last.id}`} className="btn small primary">
                  Open answers
                </Link>
                {last.status === "submitted" && last.mode === "practice" && <RetakeMissed f={f} c={quiz.comparison ?? null} />}
              </div>
            )}
          </>
        )}
      </Async>
    </>
  );
}

/** Retake without full points: a new version with only the questions the newest version did not get fully. */
function RetakeMissed({ f, c }: { f: Family; c: QuizComparison | null }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const last = f.versions.at(-1)!;
  const at = c ? c.versions.findIndex((v) => v.quiz_id === last.id) : -1;
  const missed = c && at >= 0 ? c.questions.filter((q) => q.versions[at] && (q.versions[at]!.earned ?? 0) < q.points).length : null;
  const waiting = !!last.pending_items;
  const go = useMutation({
    mutationFn: () => request<{ quiz_id: string }>(`/quizzes/${last.id}/retake`, { method: "POST", json: { scope: "not_full" } }),
    onSuccess: (made) => {
      void qc.invalidateQueries({ queryKey: ["quizzes"] });
      navigate(`/simulations/${made.quiz_id}`);
    },
  });
  return (
    <>
      <button
        type="button"
        className="btn small"
        disabled={go.isPending || waiting || missed === 0}
        title={waiting ? "Waits until every answer is graded." : missed === 0 ? "Every question has full points." : undefined}
        onClick={() => go.mutate()}
      >
        Retake without full points
      </button>
      {go.error && <ErrorNote error={go.error} />}
    </>
  );
}

function short(text: string, n = 70): string {
  return text.length > n ? `${text.slice(0, n)}…` : text;
}

/** A small grade chip as in the drawing ("Partial 2"); the full label is its accessible name. */
function Grade({ grade }: { grade: number }) {
  const tone = grade >= 3 ? "grade-mini good" : grade >= 1 ? "grade-mini warn" : "grade-mini bad";
  return (
    <span className={tone} title={gradeLabel(grade)} aria-label={gradeLabel(grade)}>
      {GRADE_LABEL[grade] ?? "Grade"} {grade}
    </span>
  );
}

function Versions({ c, terms }: { c: QuizComparison; terms: string[] }) {
  return (
    <table className="results-versions">
      <thead>
        <tr>
          <th scope="col">Question</th>
          {c.versions.map((v) => (
            <th key={v.quiz_id} scope="col">
              Version {v.version}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {c.questions.map((q) => (
          <tr key={q.question_id}>
            <td>
              <Marked text={short(q.prompt)} terms={terms} />
            </td>
            {q.versions.map((v, i) => (
              <td key={c.versions[i]!.quiz_id}>
                {!v ? (
                  <span className="muted">–</span>
                ) : v.grade === null ? (
                  <span className="muted small">{v.earned === null ? "waiting" : `${v.earned}/${q.points}`}</span>
                ) : (
                  <Grade grade={v.grade} />
                )}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/**
 * A simulation not submitted yet: its questions in full, read only, before Answer it (2026-12-04). Only the
 * questions, their type and points: no answers or expected points. Reading them does not start the clock (only
 * opening the form does).
 */
function QuestionPreview({ items }: { items: QuizItemView[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="results-preview">
      <button type="button" className="linklike small" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {open ? "Hide the questions" : `Show the ${plural(items.length, "question")}`}
      </button>
      {open && (
        <>
          <ol className="results-preview-list">
            {items.map((i) => (
              <li key={i.question_id}>
                <span className="results-preview-n">{i.position}.</span>
                <div className="results-preview-q">
                  <QuestionText text={i.prompt} />
                  {(i.type === "mcq" || i.type === "multi") && i.options && (
                    <ul className="results-preview-options">
                      {i.options.map((o) => (
                        <li key={o.key}>
                          {o.key}) {o.text}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <span className="chip small">
                  {i.type === "mcq" ? "choice" : i.type === "multi" ? "select all" : "open"}
                  {i.points_hidden ? "" : ` · ${plural(i.points, "pt")}`}
                </span>
              </li>
            ))}
          </ol>
          <p className="tiny muted" style={{ margin: 0 }}>
            Reading the questions does not start the clock.
          </p>
        </>
      )}
    </div>
  );
}

function OneVersion({
  items,
  terms,
}: {
  items: { question_id: string; prompt: string; points: number; earned?: number | null; grade?: number | null }[];
  terms: string[];
}) {
  return (
    <ul className="results-items">
      {items.map((i) => (
        <li key={i.question_id}>
          <span>
            <Marked text={short(i.prompt)} terms={terms} />
          </span>
          {i.grade !== null && i.grade !== undefined ? <Grade grade={i.grade} /> : <span className="muted small">{i.earned === null || i.earned === undefined ? "–" : `${i.earned}/${i.points}`}</span>}
        </li>
      ))}
    </ul>
  );
}

/** Phones: the latest graded answers under the simulations, as in the drawing. */
function LatestAnswers() {
  const q = useAttempts();
  const graded = (q.data ?? []).filter((a) => a.grade !== null).slice(0, 5);
  if (graded.length === 0) return null;
  return (
    <section className="results-latest" aria-labelledby="results-latest-title">
      <h2 id="results-latest-title" className="results-h">
        Latest answers
      </h2>
      <ul className="results-answers">
        {graded.map((a) => (
          <li key={a.attempt_id}>
            <AnswerLine a={a} />
          </li>
        ))}
      </ul>
      <Link to="/simulations?view=answers" className="small">
        All answers
      </Link>
    </section>
  );
}

// ---------------------------------------------------------------- answers

const useAttempts = useAllAttempts;

/** The latest change of an answer: its newest grade, else when it was written (the server sorts the same way). */
function latest(a: AttemptRow): string {
  return a.graded_at && a.graded_at > a.submitted_at ? a.graded_at : a.submitted_at;
}

/** "answered 28 Nov 2026 · graded today" when the grade came on another day. */
function whenLine(a: AttemptRow): string {
  const answered = dateLabel(a.submitted_at);
  if (!a.graded_at || dayHeading(a.graded_at) === dayHeading(a.submitted_at)) return answered;
  const graded = dayHeading(a.graded_at);
  return `answered ${answered} · graded ${graded === "Today" || graded === "Yesterday" ? graded.toLowerCase() : dateLabel(a.graded_at)}`;
}

function AnswerLine({ a, terms = [] }: { a: AttemptRow; terms?: string[] }) {
  const what = a.concepts?.map((c) => c.term).join(", ") || short(a.question, 60);
  if (terms.length > 0) {
    // While searching: the question with the matches marked (a match in the answer shows when it opens).
    return (
      <>
        <span className="results-answer-what">
          <span>{what}</span>
          <span className="muted small">
            <Marked text={short(a.question, 90)} terms={terms} />
          </span>
        </span>
        {a.grade !== null ? (
          <GradeChip grade={a.grade} status={a.assessment_status} />
        ) : (
          <span className="muted small">{a.kind === "answer" ? "Waiting for a grade" : "Not graded"}</span>
        )}
      </>
    );
  }
  return (
    <>
      <span className="results-answer-what">
        <span>
          {what}
          {isNewGrade(a.attempt_id, a.graded_at) && <span className="new-grade">New</span>}
        </span>
        {a.feedback && <span className="muted small">{short(a.feedback.split(/(?<=[.!?])\s/)[0] ?? a.feedback, 80)}</span>}
      </span>
      {a.grade !== null ? <GradeChip grade={a.grade} status={a.assessment_status} /> : <span className="muted small">{a.kind === "answer" ? "Waiting for a grade" : "Not graded"}</span>}
    </>
  );
}

const GRADES = [
  ["", "All grades"],
  ["waiting", "Waiting for a grade"],
  ["low", "Fragile or lower"],
  ["4", "Transfer (4)"],
  ["3", "Solid (3)"],
  ["2", "Partial (2)"],
  ["1", "Fragile (1)"],
  ["0", "No evidence (0)"],
] as const;

function Answers({ courseId }: { courseId?: string }) {
  const f = useFilters();
  const query = f.value("q");
  const course = courseId ?? f.value("course");
  const grade = f.value("grade");
  const when = f.value("when");
  const filtered = !!(query || (!courseId && course) || grade || when);
  const q = useInfiniteQuery({
    queryKey: ["attempts", "search", course, query, grade, when],
    queryFn: ({ pageParam }) =>
      search<AnswerPage>("/results/answers", {
        course_id: course || undefined,
        query: query || undefined,
        grade: grade || undefined,
        when: when || undefined,
        offset: pageParam,
        limit: ANSWER_PAGE,
      }),
    initialPageParam: 0,
    getNextPageParam: (last) => (last.offset + last.limit < last.total ? last.offset + last.limit : undefined),
    placeholderData: keepPreviousData,
  });
  const courses = useCourses();
  const titles = courseTitles(courses.data);
  const terms = searchTerms(query);
  const clear = () => f.set({ q: "", course: "", grade: "", when: "" });
  // ?open=<answer> (from Graded just now, Today's activity): that answer opens and comes into view (2026-11-29).
  const asked = f.value("open") || null;
  const [open, setOpen] = useState<string | null>(asked);
  const [, seenTick] = useState(0);
  const loaded = !!q.data;
  useEffect(() => {
    if (!asked || !loaded) return;
    setOpen(asked);
    markGradeSeen(asked);
    seenTick((n) => n + 1);
    document.getElementById(`answer-${asked}`)?.scrollIntoView?.({ block: "start" });
  }, [asked, loaded]);
  return (
    <>
      <div className="results-tools">
        <SearchBox value={query} label="Search answers" onSearch={(v) => f.set({ q: v })} />
        {/* On a phone the filters are chips on one line (2026-11-29); each opens the phone's own picker. */}
        <div className="results-filters">
          {!courseId && (
            <FilterChip label="Course" value={course} onChange={(v) => f.set({ course: v })}>
              <CourseOptions />
            </FilterChip>
          )}
          <FilterChip label="Grade" value={grade} onChange={(v) => f.set({ grade: v })}>
            {GRADES.map(([v, label]) => (
              <option key={v} value={v}>
                {label}
              </option>
            ))}
          </FilterChip>
          <FilterChip label="When" value={when} onChange={(v) => f.set({ when: v })}>
            <WhenOptions />
          </FilterChip>
          {filtered && (
            <button type="button" className="linklike small filter-clear" onClick={clear}>
              Clear
            </button>
          )}
        </div>
      </div>
      <Async q={q} lines={6}>
        {(data) => {
          const total = data.pages[0]?.total ?? 0;
          const shown = data.pages.flatMap((p) => p.items);
          return (
            <>
              {shown.length === 0 ? (
                <p className="muted">
                  {filtered ? (
                    <>
                      No answers match.{" "}
                      <button type="button" className="linklike" onClick={clear}>
                        Clear the search and filters
                      </button>
                    </>
                  ) : (
                    "No answers yet."
                  )}
                </p>
              ) : (
                <ul className="results-answers" aria-label="Answers">
                  {shown.map((a, i) => {
                    // A heading for each day of the latest change: a grade given today stands under Today.
                    const day = dayHeading(latest(a));
                    const showDay = i === 0 || dayHeading(latest(shown[i - 1]!)) !== day;
                    return (
                      <li key={a.attempt_id} id={`answer-${a.attempt_id}`} className={open === a.attempt_id ? "open" : undefined}>
                        {showDay && <div className="results-day">{day}</div>}
                        <button
                          type="button"
                          className="results-answer"
                          aria-expanded={open === a.attempt_id}
                          onClick={() => {
                            markGradeSeen(a.attempt_id);
                            seenTick((n) => n + 1);
                            setOpen(open === a.attempt_id ? null : a.attempt_id);
                          }}
                        >
                          <AnswerLine a={a} terms={terms} />
                        </button>
                        <span className="muted tiny results-answer-meta">
                          {titles[a.course_id] ?? ""} · {whenLine(a)}
                          {a.quiz_id && (
                            <>
                              {" · "}
                              <Link to={`/simulations/${a.quiz_id}`}>simulation</Link>
                            </>
                          )}
                        </span>
                        {open === a.attempt_id && <AnswerDetail row={a} />}
                      </li>
                    );
                  })}
                </ul>
              )}
              <ShowMore shown={shown.length} total={total} step={ANSWER_PAGE} more={() => void q.fetchNextPage()} />
              {shown.length > 0 && <p className="tiny muted results-count">{countLine(shown.length, total, filtered)}</p>}
              <p className="tiny muted">AI grades are study feedback, not a score.</p>
            </>
          );
        }}
      </Async>
    </>
  );
}
