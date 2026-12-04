import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { request } from "../api";
import { CopyButton } from "../components/Copy";
import { StudyIn } from "../components/StudyIn";
import { AwaitingGrade, QuizForm } from "../components/QuizForm";
import { OneSwitch, readOne, useArrowSteps, writeOne } from "../components/OneSwitch";
import { MathText } from "../components/Markdown";
import { Async, Card, Empty, ErrorNote, GradeChip, HeadLoading, PageHead } from "../components/ui";
import { ATTEMPT_KIND, GRADE_LABEL, dateLabel, dateTime, gradeLabel, gradedBy, plural } from "../format";
import { courseTitles, keys, useCourses, useQuiz } from "../queries";
import type { QuizComparison, QuizItemView, QuizSummary, QuizView } from "../types";
import { QuestionText, richQuestion } from "../components/QuestionText";
import { ClosedEditor, scoringLine } from "../components/SelectAll";

/** A retake answers seen questions; the first version stays the benchmark (2026-11-26). */
export function VersionChips({ q }: { q: { version?: number; same_day_practice?: boolean } }) {
  if (!q.version || q.version < 2) return null;
  return (
    <>
      <span className="chip" title="The same questions again; the first version stays the benchmark.">
        Version {q.version} · seen questions
      </span>
      {q.same_day_practice && (
        <span className="chip" title="Taken the same day as an earlier version: it does not change your review schedule.">
          Practice only
        </span>
      )}
    </>
  );
}

export function similarMessage(quiz: { quiz_id: string; title: string; course_id: string }) {
  return `Let's do a new simulation like "${quiz.title}" (quiz_id ${quiz.quiz_id}, course_id ${quiz.course_id}): similar, new questions on the same topics, kinds and Bloom levels, never the same questions.`;
}

/** Take a submitted simulation again, or ask for similar, new questions (2026-11-26). */
function Retake({ quiz, course }: { quiz: QuizView; course: string }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const missed = quiz.items.filter((i) => (i.earned ?? 0) < i.points).length;
  const pending = quiz.pending_items ?? 0;
  const go = useMutation({
    mutationFn: (scope: "all" | "not_full") =>
      request<{ quiz_id: string; version: number }>(`/quizzes/${quiz.quiz_id}/retake`, { method: "POST", json: { scope } }),
    onSuccess: (made) => {
      void qc.invalidateQueries({ queryKey: ["quizzes"] });
      void qc.invalidateQueries({ queryKey: keys.course(quiz.course_id) });
      navigate(`/simulations/${made.quiz_id}`);
    },
  });
  return (
    <Card id="retake" title="Take it again">
      <div className="stack" style={{ gap: 10 }}>
        <p className="small" style={{ margin: 0 }}>
          A retake is a new version with the same questions; this one stays as it is, and the versions are compared per
          question. The first version stays the benchmark. Taken the same day as an earlier version, a retake is practice only:
          it does not change your review schedule.
        </p>
        <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
          <button type="button" className="btn small" disabled={go.isPending} onClick={() => go.mutate("all")}>
            Retake all questions
          </button>
          <button
            type="button"
            className="btn small"
            disabled={go.isPending || pending > 0 || missed === 0}
            onClick={() => go.mutate("not_full")}
          >
            Retake questions without full points ({missed})
          </button>
          <StudyIn course={{ id: quiz.course_id, title: course }} ask={{ label: "Similar, new questions", message: similarMessage(quiz) }} />
        </div>
        {pending > 0 && <span className="tiny muted">Retaking only the missed questions waits until every answer is graded.</span>}
        {go.error && <ErrorNote error={go.error} />}
      </div>
    </Card>
  );
}

function points(v: { earned: number | null } | null, max: number) {
  if (!v) return "—";
  return v.earned === null ? "awaiting a grade" : `${v.earned} / ${max}`;
}

/** Every version side by side, per question of the first version (2026-11-26). */
function Comparison({ c, current }: { c: QuizComparison; current: string }) {
  return (
    <Card title="All versions" meta={plural(c.versions.length, "version")}>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Question</th>
              {c.versions.map((v) => (
                <th key={v.quiz_id} className="nowrap">
                  {v.quiz_id === current ? (
                    `Version ${v.version}`
                  ) : (
                    <Link to={`/simulations/${v.quiz_id}`}>Version {v.version}</Link>
                  )}
                  <div className="tiny muted">
                    {v.version === 1 ? "Benchmark" : v.scope === "not_full" ? "Missed only" : "All questions"}
                    {v.same_day_practice ? " · practice only" : ""}
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {c.questions.map((q) => (
              <tr key={q.question_id}>
                <td>
                  {q.position}. <MathText text={q.prompt.length > 90 ? `${q.prompt.slice(0, 90)}…` : q.prompt} />
                </td>
                {q.versions.map((v, i) => (
                  <td key={c.versions[i]!.quiz_id} className="nowrap">
                    {points(v, q.points)}
                  </td>
                ))}
              </tr>
            ))}
            <tr>
              <td>
                <strong>Total</strong>
              </td>
              {c.versions.map((v) => (
                <td key={v.quiz_id} className="nowrap">
                  {v.status === "submitted" ? `${v.earned_points} / ${v.max_points}` : "Not submitted"}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Score({ q }: { q: Pick<QuizSummary, "status" | "earned_points" | "max_points" | "pending_items"> }) {
  if (q.status === "open") return <span className="chip warn">Not submitted</span>;
  return (
    <span className="row" style={{ gap: 6 }}>
      <strong>
        {q.earned_points} / {q.max_points}
      </strong>
      {!!q.pending_items && <span className="chip">{q.pending_items} awaiting a grade</span>}
    </span>
  );
}

export function QuizTable({ quizzes, titles }: { quizzes: QuizSummary[]; titles?: Record<string, string> }) {
  if (quizzes.length === 0) {
    return <Empty title="No simulations yet">Ask your assistant for a midterm simulation once you have studied the material.</Empty>;
  }
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Simulation</th>
            {titles && <th>Course</th>}
            <th>Questions</th>
            <th>Created</th>
            <th>Score</th>
          </tr>
        </thead>
        <tbody>
          {quizzes.map((q) => (
            <tr key={q.id}>
              <td>
                <Link to={`/simulations/${q.id}`} style={{ fontWeight: 600 }}>
                  {q.title}
                </Link>
                {q.mode === "diagnostic" && <span className="chip" style={{ marginLeft: 8 }}>Diagnostic</span>}
                {(q.version ?? 1) > 1 && (
                  <span style={{ marginLeft: 8 }}>
                    <VersionChips q={q} />
                  </span>
                )}
              </td>
              {titles && <td className="small">{titles[q.course_id] ?? ""}</td>}
              <td>{q.items}</td>
              <td className="small nowrap">{dateLabel(q.created_at)}</td>
              <td>
                <Score q={q} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** A select-all option after submitting: ticked and correct, ticked and wrong, or a correct one not ticked. */
function multiMark(item: QuizItemView, key: string): { cls: string; chip: ReactNode } {
  // The key the answer was graded with: an edit later never regrades (F2).
  const correct = (item.scoring?.correct_options ?? item.correct_options ?? []).includes(key);
  const ticked = (item.scoring?.ticked ?? item.selected_options ?? []).includes(key);
  if (ticked && correct) return { cls: "correct picked", chip: <span className="chip good">Correct</span> };
  if (ticked) return { cls: "picked", chip: <span className="chip bad">Not correct</span> };
  if (correct) return { cls: "correct", chip: <span className="chip">Missed</span> };
  return { cls: "", chip: null };
}

function keyChanged(item: QuizItemView): boolean {
  const now = item.correct_options ?? (item.correct_option ? [item.correct_option] : []);
  return [...now].sort().join() !== [...(item.scoring?.correct_options ?? [])].sort().join();
}

function Item({
  item,
  submitted,
  titleId,
  mark,
  edit,
}: {
  item: QuizItemView;
  submitted: boolean;
  titleId?: string;
  /** One at a time: the open question is one card, with its grade and points in the heading. */
  mark?: ReactNode;
  /** Closed questions can be edited after submitting (F2, 2026-12-05). */
  edit?: { quizId: string; courseId: string };
}) {
  const [editing, setEditing] = useState(false);
  const picked = item.answer?.match(/^([A-H])\)/)?.[1];
  const closed = item.type === "mcq" || item.type === "multi";
  if (editing && edit) {
    return (
      <li className="stack" style={{ gap: 10 }}>
        <strong id={titleId} tabIndex={titleId ? -1 : undefined}>
          {item.position}. Edit question
        </strong>
        <ClosedEditor quizId={edit.quizId} courseId={edit.courseId} item={item} onDone={() => setEditing(false)} />
      </li>
    );
  }
  return (
    <li className="stack" style={{ gap: 10 }}>
      <div className="row" style={{ justifyContent: "space-between", alignItems: "baseline" }}>
        <strong id={titleId} tabIndex={titleId ? -1 : undefined}>
          {richQuestion(item.prompt) ? <><span className="sr-only">Question </span>{item.position}.</> : <>{item.position}. <MathText text={item.prompt} /></>}
        </strong>
        {mark ? (
          <span className="row nowrap" style={{ gap: 8 }}>
            {mark}
            <span className="tiny muted">
              {item.earned === null || item.earned === undefined ? "–" : item.earned}/{item.points}
            </span>
          </span>
        ) : (
          <span className="small muted">
            {submitted && item.earned !== null && item.earned !== undefined ? `${item.earned} / ` : ""}
            {plural(item.points, "point")}
          </span>
        )}
      </div>
      {richQuestion(item.prompt) && <QuestionText text={item.prompt} className="quiz-q-text" />}
      {item.type === "mcq" && !item.scoring && item.options && (
        <ul className="options">
          {item.options.map((o) => {
            const correct = submitted && item.correct_option === o.key;
            const mine = picked === o.key;
            return (
              <li key={o.key} className={[correct ? "correct" : "", mine ? "picked" : ""].join(" ")}>
                <span className="key">{o.key}</span>
                <span style={{ flex: 1 }}>
                  <MathText text={o.text} />
                </span>
                {mine && <span className="chip">Your answer</span>}
                {correct && <span className="chip good">Correct</span>}
              </li>
            );
          })}
        </ul>
      )}
      {(item.type === "multi" || item.scoring) && item.options && (
        <ul className="options" aria-label="Options, select all that apply">
          {item.options.map((o) => {
            const m = submitted ? multiMark(item, o.key) : { cls: "", chip: null };
            return (
              <li key={o.key} className={m.cls}>
                <span className="key">{o.key}</span>
                <span style={{ flex: 1 }}>
                  <MathText text={o.text} />
                </span>
                {m.chip}
              </li>
            );
          })}
        </ul>
      )}
      {submitted && item.scoring && <div className="tiny muted">{scoringLine(item.scoring)}</div>}
      {submitted && item.scoring && keyChanged(item) && (
        <div className="tiny muted">
          The question was edited after this answer: graded with the key at the time; now correct:{" "}
          {(item.correct_options ?? (item.correct_option ? [item.correct_option] : [])).join(", ")}.
        </div>
      )}
      {submitted && item.type === "multi" && !(item.selected_options ?? []).length && (
        <div className="small muted">{ATTEMPT_KIND[item.kind ?? ""] ?? "No answer"}</div>
      )}
      {submitted && item.type === "open" && (
        <div className="answer pre">{item.kind === "answer" ? item.answer : ATTEMPT_KIND[item.kind ?? ""] ?? "No answer"}</div>
      )}
      {submitted && item.type === "mcq" && !item.scoring && !picked && <div className="small muted">{ATTEMPT_KIND[item.kind ?? ""] ?? "No answer"}</div>}
      {submitted && (
        <div className="row">
          {item.grade === null || item.grade === undefined ? (
            item.type === "open" && item.kind === "answer" ? (
              <span className="chip">Answer saved · waiting for a grade</span>
            ) : null
          ) : (
            <GradeChip grade={item.grade} status={item.assessment_status} />
          )}
          {item.unsure && <span className="chip">Unsure</span>}
          {item.guessing && <span className="chip">Guess</span>}
          {edit && closed && (
            <button type="button" className="btn small ghost" onClick={() => setEditing(true)} style={{ marginLeft: "auto" }}>
              Edit question
            </button>
          )}
        </div>
      )}
      {item.feedback && (
        <div className="feedback">
          <div className="tiny muted">Feedback from {gradedBy(item.graded_by, item.grader)}</div>
          <div className="pre small">{item.feedback}</div>
        </div>
      )}
      {submitted && item.expected_points && item.expected_points.length > 0 && (
        <details>
          <summary className="small" style={{ cursor: "pointer" }}>
            What a full answer covers
          </summary>
          <ul className="small">
            {item.expected_points.map((p, i) => (
              <li key={i}>
                <MathText text={p} />
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

/*
 * One at a time (mockup `simulation-views`, 2026-11-29): a submitted simulation as a short list like Results ›
 * Answers, one question open, Previous and Next. Off (the default) every question is open. Remembered in this
 * browser; the open question is in the address (?q=<number>, 0 for none).
 */
/** The first question without full points, else the first. */
function firstToOpen(items: QuizItemView[]): QuizItemView | undefined {
  return items.find((i) => (i.earned ?? 0) < i.points) ?? items[0];
}

function MiniGrade({ item }: { item: QuizItemView }) {
  if (item.grade === null || item.grade === undefined) {
    return item.type === "open" && item.kind === "answer" ? <span className="grade-mini">Waiting</span> : <span />;
  }
  const tone = item.grade >= 3 ? "grade-mini good" : item.grade >= 1 ? "grade-mini warn" : "grade-mini bad";
  return (
    <span className={tone} title={gradeLabel(item.grade)}>
      {GRADE_LABEL[item.grade] ?? "Grade"} {item.grade}
    </span>
  );
}

function OneAtATime({ items, edit }: { items: QuizItemView[]; edit: { quizId: string; courseId: string } }) {
  const [params, setParams] = useSearchParams();
  const asked = params.get("q");
  const open = asked === null ? firstToOpen(items) : items.find((i) => String(i.position) === asked);
  const at = open ? items.indexOf(open) : -1;
  const moved = useRef(false);
  const go = (item: QuizItemView | null) => {
    moved.current = true;
    const next = new URLSearchParams(params);
    next.set("q", item ? String(item.position) : "0");
    setParams(next, { replace: true });
  };
  useEffect(() => {
    if (!moved.current || !open) return;
    moved.current = false;
    // The opened question's heading takes the focus, so it comes into view and a screen reader reads it.
    document.getElementById(`sim-q-${open.position}`)?.focus();
  }, [open]);
  useArrowSteps(items.length > 0, (d) => {
    const next = at < 0 ? (d > 0 ? items[0] : undefined) : items[at + d];
    if (next) go(next);
  });
  if (items.length === 0) return null;
  return (
    <Card>
      <ul className="sim-rows" aria-label="Questions">
        {items.map((i, k) => {
          const on = k === at;
          return (
            <li key={i.question_id} className={on ? "open" : undefined}>
              {/* The open question is one card: no row above it repeats its text (2026-11-29). */}
              {!on && (
                <button type="button" className="sim-row" aria-expanded={false} onClick={() => go(i)}>
                  <span className="sim-row-n">{i.position}.</span>
                  <span className="sim-row-q">{i.prompt}</span>
                  <MiniGrade item={i} />
                  <span className="tiny muted sim-row-p">
                    {i.earned === null || i.earned === undefined ? "–" : i.earned}/{i.points}
                  </span>
                </button>
              )}
              {on && (
                <div className="sim-open">
                  <ol className="list" style={{ listStyle: "none" }}>
                    <Item item={i} submitted titleId={`sim-q-${i.position}`} mark={<MiniGrade item={i} />} edit={edit} />
                  </ol>
                  <div className="sim-nav">
                    <button type="button" className="btn small" disabled={k === 0} onClick={() => go(items[k - 1] ?? null)}>
                      ‹ Previous
                    </button>
                    <span className="tiny muted">
                      {k + 1} of {items.length}
                    </span>
                    <button
                      type="button"
                      className="btn small primary"
                      disabled={k === items.length - 1}
                      onClick={() => go(items[k + 1] ?? null)}
                    >
                      Next ›
                    </button>
                  </div>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

export function SimulationPage() {
  const { quizId = "" } = useParams();
  const q = useQuiz(quizId);
  const courses = useCourses();
  const titles = courseTitles(courses.data);
  const [onlyMissed, setOnlyMissed] = useState(false);
  const [one, setOne] = useState(readOne);
  const [params, setParams] = useSearchParams();
  // The open question in the address (?q=<number>, 0 for none); null lets the view pick the first one to open.
  const setQ = (q: string | null) =>
    setParams(
      (p) => {
        const next = new URLSearchParams(p);
        if (q === null) next.delete("q");
        else next.set("q", q);
        return next;
      },
      { replace: true },
    );
  const toggleOne = (on: boolean) => {
    setOne(on);
    writeOne(on);
    setQ(null);
  };
  return (
    <div className="page">
      <Async q={q} lines={8} head={<HeadLoading crumbs />}>
        {(quiz) => {
          const submitted = quiz.status === "submitted";
          const items = onlyMissed ? quiz.items.filter((i) => (i.earned ?? 0) < i.points) : quiz.items;
          return (
            <>
              <PageHead
                title={quiz.title}
                crumbs={[
                  { to: "/simulations", label: "Results" },
                  { to: `/courses/${quiz.course_id}?tab=simulations`, label: titles[quiz.course_id] ?? "Course" },
                ]}
                sub={
                  submitted
                    ? `Submitted ${quiz.submitted_at ? dateTime(quiz.submitted_at) : ""}`
                    : `Created ${dateTime(quiz.created_at)} · not submitted yet`
                }
              >
                {quiz.mode === "diagnostic" && <span className="chip">Diagnostic</span>}
                <VersionChips q={quiz} />
                {submitted && (
                  <Score
                    q={{ status: quiz.status, earned_points: quiz.earned_points ?? 0, max_points: quiz.max_points ?? 0, pending_items: quiz.pending_items ?? 0 }}
                  />
                )}
              </PageHead>
              {!submitted && (
                <>
                  <p className="small muted">
                    Answer here or in your assistant's form; both save to the same simulation. Answer keys appear after you submit.
                  </p>
                  <QuizForm key={quiz.quiz_id} quiz={quiz} one={{ on: one, onToggle: toggleOne, q: params.get("q"), setQ }} />
                </>
              )}
              {submitted && !!quiz.pending_items && <AwaitingGrade quiz={quiz} />}
              {submitted && quiz.note && <p className="small muted">{quiz.note}</p>}
              {quiz.comparison && <Comparison c={quiz.comparison} current={quiz.quiz_id} />}
              {submitted && quiz.mode === "practice" && <Retake quiz={quiz} course={titles[quiz.course_id] ?? "this course"} />}
              {submitted && (
                <div className="sim-view-bar">
                  <label className="row small sim-only-missed">
                    <input type="checkbox" checked={onlyMissed} onChange={(e) => setOnlyMissed(e.target.checked)} />
                    Show only questions without full points
                  </label>
                  {/* Switched on: the first question without full points opens (no question in the address). */}
                  <OneSwitch on={one} onChange={toggleOne} />
                </div>
              )}
              {submitted && one && <OneAtATime items={items} edit={{ quizId: quiz.quiz_id, courseId: quiz.course_id }} />}
              {submitted && !one && (
                <Card>
                  <ol className="list" style={{ listStyle: "none" }}>
                    {items.map((i) => (
                      <Item
                        key={i.question_id}
                        item={i}
                        submitted={submitted}
                        edit={{ quizId: quiz.quiz_id, courseId: quiz.course_id }}
                      />
                    ))}
                  </ol>
                </Card>
              )}
              <p className="tiny muted">
                Simulation ID: <span className="nowrap">{quiz.quiz_id}</span> <CopyButton text={quiz.quiz_id} label="Copy ID" className="btn small ghost" />
              </p>
            </>
          );
        }}
      </Async>
    </div>
  );
}
