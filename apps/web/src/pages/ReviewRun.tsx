import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { newKey, request } from "../api";
import { SavedPhotos } from "../components/Photos";
import { StudyIn } from "../components/StudyIn";
import { Async, ErrorNote, GradeChip, PageHead } from "../components/ui";
import { WaitingForGrade } from "../components/WaitingForGrade";
import { plural, timeOnly } from "../format";
import { GRADING_REASONS, beingGraded, canGrade, feedbackFrom } from "../grading";
import { courseTitles, keys, useCourses, useGrading } from "../queries";
import type { ReviewRunItem, ReviewRunStart, ReviewRunView } from "../types";
import { ReviewAnswer, SAVE_KEY, SAVE_KEY_ARIA, isSaveKey } from "./Answer";
import { QuestionText } from "../components/QuestionText";
import { toggled } from "../components/QuizForm";
import { scoringLine } from "../components/SelectAll";

/**
 * Review now (UI direction, 2026-11-27): the concepts of a course that are due, one saved question each, answered from
 * memory here; then one summary and Grade my answers in….
 *
 * 2026-11-28: the review is kept on the server (``/reviews/runs``), so leaving and coming back continues at the first
 * question without an answer. The numbered dots and Previous / Next move around it; a saved answer shows read-only,
 * with Change answer while it still waits for a grade. A concept with only a multiple-choice question is asked that way
 * and checked at once.
 */
export function ReviewRunPage() {
  const { courseId = "" } = useParams();
  const title = courseTitles(useCourses().data)[courseId] ?? "this course";
  // Every visit asks the server again: it continues the open review, or starts one with what is due now.
  const q = useQuery({
    queryKey: ["review-run", courseId],
    queryFn: () => request<ReviewRunStart>("/reviews/runs", { json: { course_id: courseId } }),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnMount: "always",
    retry: false,
  });
  return (
    <div className="page review-run">
      <Async q={q} lines={4}>
        {(r) =>
          r.run ? (
            <Run key={r.run.id} first={r.run} title={title} />
          ) : (
            <NothingToAsk r={r} courseId={courseId} title={title} />
          )
        }
      </Async>
    </div>
  );
}

function NothingToAsk({ r, courseId, title }: { r: ReviewRunStart; courseId: string; title: string }) {
  const without = r.without_question ?? [];
  const waiting = r.waiting ?? [];
  return (
    <>
      <PageHead title={`Review ${title}`} />
      {waiting.length > 0 && (
        // No concept count here: one answer can cover two concepts, so it would not match the answers below.
        <p>
          {without.length === 0 ? `Everything due in ${title} is answered` : "Everything else due here is answered"} and waits for a
          grade. Once your assistant grades the answers below, the next review dates follow.
        </p>
      )}
      {without.length === 0 && waiting.length === 0 && <p className="muted">Nothing is due in {title} now.</p>}
      <Without courseId={courseId} title={title} without={without} />
      <WaitingForGrade courseId={courseId} />
      <p>
        <Link to="/review" className="btn">
          Back to Review
        </Link>
      </p>
    </>
  );
}

function Without({ courseId, title, without }: { courseId: string; title: string; without: { term: string }[] }) {
  if (without.length === 0) return null;
  return (
    <div className="review-run-without">
      <p className="small">
        {without.map((c) => c.term).join(", ")} {without.length === 1 ? "has" : "have"} no saved question to answer here yet. Your
        assistant asks new ones:
      </p>
      <StudyIn course={{ id: courseId, title }} review={{}} />
    </div>
  );
}

/** The next question without an answer after ``from`` (then from the start), or null when all have one. */
function nextOpen(run: ReviewRunView, from: number): number | null {
  const open = run.items.filter((i) => !i.answer).map((i) => i.position);
  return open.find((p) => p > from) ?? open[0] ?? null;
}

function stateOf(item: ReviewRunItem): "saved" | "dont_know" | "open" {
  return !item.answer ? "open" : item.answer.kind === "dont_know" ? "dont_know" : "saved";
}

const STATE_WORDS = { saved: "saved", dont_know: "I don't know", open: "not answered" };

function Run({ first, title }: { first: ReviewRunView; title: string }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [run, setRun] = useState(first);
  // null = the summary at the end
  const [pos, setPos] = useState<number | null>(first.next_position);
  const [changing, setChanging] = useState(false);
  const [confirmEnd, setConfirmEnd] = useState(false);
  const left = run.total - run.answered;
  const end = useMutation({
    mutationFn: () => request<ReviewRunView>(`/reviews/runs/${run.id}/end`, { method: "POST" }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.reviewRuns });
      void navigate("/review");
    },
  });
  const go = (p: number | null) => {
    setChanging(false);
    setConfirmEnd(false);
    setPos(p);
  };
  const saved = (next: ReviewRunView, at: number, closed: boolean) => {
    setRun(next);
    setChanging(false);
    // a multiple-choice answer stays on screen with its check; an open answer moves on
    if (!closed) setPos(nextOpen(next, at));
  };
  const item = pos === null ? undefined : run.items[pos];
  // Grading in the app (2026-11-29): answers saved here are graded right after saving; look again until each grade
  // has arrived, without ever showing less than the learner already saved.
  const g = useGrading().data;
  const grading = run.items.some((i) => beingGraded(i.answer, g));
  const poll = useQuery({
    queryKey: ["review-run-view", run.id],
    queryFn: () => request<ReviewRunView>(`/reviews/runs/${run.id}`),
    enabled: grading,
    refetchInterval: grading ? 2500 : false,
    refetchOnWindowFocus: false,
  });
  useEffect(() => {
    const next = poll.data;
    if (next) setRun((now) => (next.answered >= now.answered ? next : now));
  }, [poll.dataUpdatedAt]);
  const dots = useRef<HTMLOListElement>(null);
  useEffect(() => {
    // On a phone the dots scroll sideways (2026-11-29): keep the current one in view.
    const now = dots.current?.querySelector<HTMLElement>('[aria-current="step"]');
    now?.scrollIntoView?.({ block: "nearest", inline: "center" });
  }, [pos]);
  return (
    <>
      <div className="review-run-top">
        {run.open && left > 0 ? (
          <button type="button" className="linklike muted small" aria-expanded={confirmEnd} onClick={() => setConfirmEnd(!confirmEnd)}>
            <span aria-hidden="true">✕</span> End review
          </button>
        ) : (
          <Link to="/review" className="muted small">
            <span aria-hidden="true">✕</span> Back to Review
          </Link>
        )}
        <span className="muted small">
          {item ? `${item.position + 1} of ${run.total}` : `${run.answered} of ${run.total} answered`}
          {item?.answer && run.answered > 0 ? ` · ${run.answered} saved` : ""}
        </span>
      </div>
      {confirmEnd && (
        <div className="notice small row" role="group" aria-label="End the review">
          <span>
            {plural(left, "question")} {left === 1 ? "is" : "are"} not answered. {left === 1 ? "It stays" : "They stay"} due.
          </span>
          <button type="button" className="btn small" disabled={end.isPending} onClick={() => end.mutate()}>
            End review
          </button>
          <button type="button" className="btn small ghost" onClick={() => setConfirmEnd(false)}>
            Keep going
          </button>
          {end.error && <ErrorNote error={end.error} />}
        </div>
      )}
      <ol ref={dots} className="review-dots" aria-label="Questions in this review">
        {run.items.map((i) => {
          const state = stateOf(i);
          const busy = beingGraded(i.answer, g);
          const graded = state === "saved" && i.answer?.grade != null && i.question_type === "open";
          const words = busy ? "being graded" : graded ? "graded" : STATE_WORDS[state];
          return (
            <li key={i.position}>
              <button
                type="button"
                className={`review-dot ${state}${busy ? " grading" : ""}${graded ? " graded" : ""}`}
                aria-current={i.position === pos ? "step" : undefined}
                aria-label={`Question ${i.position + 1}: ${i.term}, ${words}`}
                title={`${i.term} · ${words}`}
                onClick={() => go(i.position)}
              >
                {i.position + 1}
              </button>
            </li>
          );
        })}
      </ol>
      {item ? (
        <>
          <p className="muted small review-run-what">
            {title} · {item.term} · {item.question_type === "mcq" ? "choose one" : item.question_type === "multi" ? "select all that apply" : "from memory"}
            {item.question_type !== "open" && !item.answer ? " · no open question saved yet" : ""}
          </p>
          {!item.answer ? (
            !run.open ? (
              <p className="notice small">This review has ended, so this question was not answered here. It stays due.</p>
            ) : item.question_type !== "open" ? (
              <ChoiceAnswer key={item.position} run={run} item={item} onSaved={(r) => saved(r, item.position, true)} />
            ) : (
              <ReviewAnswer
                key={item.position}
                courseId={run.course_id}
                item={item}
                review={{
                  runId: run.id,
                  position: item.position,
                  onSaved: (r) => saved(r, item.position, false),
                  onSkip: () => go(item.position + 1 < run.total ? item.position + 1 : null),
                }}
              />
            )
          ) : changing && item.answer.can_change ? (
            <ReviewAnswer
              courseId={run.course_id}
              item={item}
              review={{
                runId: run.id,
                position: item.position,
                change: { text: item.answer.answer_text, note: item.answer.learner_note, unsure: item.answer.unsure },
                onSaved: (r) => saved(r, item.position, false),
                onCancel: () => setChanging(false),
              }}
            />
          ) : (
            <Answered item={item} runId={run.id} onRun={setRun} onChange={() => setChanging(true)} />
          )}
          {!changing && (
            <div className="row review-run-nav">
              <button type="button" className="btn ghost" disabled={item.position === 0} onClick={() => go(item.position - 1)}>
                ← Previous
              </button>
              <button
                type="button"
                className="btn ghost"
                onClick={() => go(item.position + 1 < run.total ? item.position + 1 : null)}
              >
                {item.position + 1 < run.total ? "Next →" : "Summary →"}
              </button>
              {item.answer && (
                <>
                  <span style={{ flex: 1 }} />
                  {run.next_position !== null && run.open ? (
                    <button type="button" className="btn primary" onClick={() => go(nextOpen(run, item.position))}>
                      Go to the next open one · {(nextOpen(run, item.position) ?? 0) + 1}
                    </button>
                  ) : (
                    <button type="button" className="btn primary" onClick={() => go(null)}>
                      See the summary
                    </button>
                  )}
                </>
              )}
            </div>
          )}
        </>
      ) : (
        <Summary run={run} title={title} onOpen={go} />
      )}
    </>
  );
}

function Answered({ item, runId, onRun, onChange }: { item: ReviewRunItem; runId: string; onRun: (r: ReviewRunView) => void; onChange: () => void }) {
  const a = item.answer!;
  const waiting = a.status === "saved_awaiting_evaluation" || a.status === "evaluating";
  const g = useGrading().data;
  const busy = beingGraded(a, g);
  const from = feedbackFrom(a);
  // Grade again after a failure (the reason is shown); with the learner's key only, never another provider.
  const again = useMutation({
    mutationFn: () => request(`/attempts/${a.attempt_id}/evaluate`, { method: "POST" }),
    onSettled: () => {
      void request<ReviewRunView>(`/reviews/runs/${runId}`).then(onRun);
    },
  });
  return (
    <div className="card stack review-answered" style={{ gap: 10 }}>
      <QuestionText text={item.prompt} style={{ margin: 0, fontWeight: 600 }} />
      {item.question_type === "mcq" && item.options ? (
        <ul className="review-choices" aria-label="Options">
          {item.options.map((o) => {
            const chosen = o.key === a.selected_option;
            const right = o.key === a.correct_option;
            return (
              <li key={o.key} className={right ? "right" : chosen ? "wrong" : undefined}>
                <span>
                  {o.key}) {o.text}
                </span>
                {chosen && <span className="small muted"> · your choice</span>}
                {right && !chosen && <span className="small muted"> · correct</span>}
              </li>
            );
          })}
        </ul>
      ) : item.question_type === "multi" && item.options ? (
        <ul className="review-choices" aria-label="Options">
          {item.options.map((o) => {
            const chosen = (a.selected_options ?? []).includes(o.key);
            const right = (a.correct_options ?? []).includes(o.key);
            return (
              <li key={o.key} className={right ? "right" : chosen ? "wrong" : undefined}>
                <span>
                  {o.key}) {o.text}
                </span>
                {chosen && <span className="small muted"> · {right ? "your tick, correct" : "your tick, not correct"}</span>}
                {right && !chosen && <span className="small muted"> · correct, missed</span>}
              </li>
            );
          })}
        </ul>
      ) : null}
      {a.scoring && <p className="tiny muted" style={{ margin: 0 }}>{scoringLine(a.scoring)}</p>}
      <p className="tiny muted review-answer-label" style={{ margin: 0 }}>
        {a.kind === "dont_know" ? "You said you don't know" : "Your answer"} · saved {timeOnly(a.submitted_at)}
        {busy ? " · being graded" : waiting ? " · waiting for a grade" : ""}
      </p>
      {a.kind === "answer" && item.question_type === "open" && (
        <div className="chat-form-answer pre" aria-label="Your answer">
          {a.answer_text || "(photos only)"}
        </div>
      )}
      <SavedPhotos ids={a.photos} label="Photos saved with your answer" />
      {(a.unsure || a.guessing || a.grade !== null) && (
        <div className="row tiny" style={{ gap: 8, flexWrap: "wrap" }}>
          {a.unsure && <span className="chip">Unsure</span>}
          {a.guessing && <span className="chip">I guessed</span>}
          {a.grade !== null && <GradeChip grade={a.grade} status={a.grade_status} />}
        </div>
      )}
      {a.feedback && (a.evaluator_kind === "deterministic" || !waiting) && <p className="small review-feedback">{a.feedback}</p>}
      {from && !waiting && <p className="tiny muted grading-from">{from} · AI study feedback, not an exam score</p>}
      {waiting && !busy && a.evaluation_error && (
        <div className="notice warn small row" style={{ gap: 8, margin: 0 }}>
          <span>{GRADING_REASONS[a.evaluation_error] ?? "Grading did not work this time. Your answer is saved."}</span>
          {canGrade(g) && a.photos.length === 0 && (
            <button type="button" className="btn small" disabled={again.isPending} onClick={() => again.mutate()}>
              Grade again
            </button>
          )}
        </div>
      )}
      {a.learner_note && (
        <p className="small muted" style={{ margin: 0 }}>
          Note for your assistant: {a.learner_note}
        </p>
      )}
      {a.can_change && (
        <p className="small" style={{ margin: 0 }}>
          <button type="button" className="linklike" onClick={onChange}>
            Change answer
          </button>
          <span className="muted"> · possible until it is graded</span>
        </p>
      )}
    </div>
  );
}

/** A concept with only a multiple-choice question (2026-11-28): checked at once by RecallSpring, no model. */
export function ChoiceAnswer({ run, item, onSaved }: { run: ReviewRunView; item: ReviewRunItem; onSaved: (r: ReviewRunView) => void }) {
  const qc = useQueryClient();
  const multi = item.question_type === "multi";
  const [choice, setChoice] = useState<string | null>(null);
  // Select all that apply (F2): the ticked options, sorted.
  const [ticks, setTicks] = useState<string[]>([]);
  const [guess, setGuess] = useState(false);
  const chosen = multi ? ticks.length > 0 : choice !== null;
  // one client request per choice, so a retry never saves twice and a new choice is a new answer
  const keyFor = useRef(new Map<string, string>());
  const options = item.options ?? [];
  const save = useMutation({
    mutationFn: (kind: "answer" | "dont_know") => {
      const sig = `${kind}:${multi ? ticks.join(",") : choice}:${guess}`;
      if (!keyFor.current.has(sig)) keyFor.current.set(sig, newKey());
      const key = keyFor.current.get(sig)!;
      return request<ReviewRunView>(`/reviews/runs/${run.id}/items/${item.position}/answer`, {
        key,
        json: {
          client_request_id: key,
          kind,
          option: kind === "answer" && !multi ? choice : null,
          options: kind === "answer" && multi ? ticks : null,
          guessing: kind === "answer" && guess,
        },
      });
    },
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: keys.reviews });
      void qc.invalidateQueries({ queryKey: keys.reviewRuns });
      void qc.invalidateQueries({ queryKey: keys.dashboard });
      onSaved(r);
    },
  });
  const onKey = (e: KeyboardEvent<HTMLFormElement>) => {
    if (isSaveKey(e)) {
      if (chosen && !save.isPending) save.mutate("answer");
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key.toLowerCase();
    const n = /^[1-9]$/.test(k) ? Number(k) - 1 : -1;
    const hit = options[n] ?? options.find((o) => o.key.toLowerCase() === k);
    if (!hit || e.target instanceof HTMLTextAreaElement) return;
    if (multi) {
      // a number key ticks or unticks; the space bar on a focused box does the same
      if (e.target instanceof HTMLInputElement && e.key === " ") return;
      e.preventDefault();
      setTicks(toggled(ticks, hit.key));
    } else setChoice(hit.key);
  };
  return (
    <form
      className="card stack"
      style={{ gap: 10 }}
      onKeyDown={onKey}
      onSubmit={(e) => {
        e.preventDefault();
        if (chosen) save.mutate("answer");
      }}
    >
      <fieldset className="review-choice-set">
        <legend style={{ fontWeight: 600 }}>
          <QuestionText text={item.prompt} />
        </legend>
        {multi && (
          <p className="small muted" style={{ margin: "0 0 4px" }}>
            {item.select ? `Select ${item.select}.` : "Select all that apply."}
            {item.select ? ` ${ticks.length} of ${item.select} selected.` : ""}
          </p>
        )}
        {options.map((o, n) => (
          <label key={o.key} className="review-choice" title={`Key ${n + 1}`}>
            {multi ? (
              <input type="checkbox" checked={ticks.includes(o.key)} onChange={() => setTicks(toggled(ticks, o.key))} />
            ) : (
              <input type="radio" name={`choice-${item.position}`} checked={choice === o.key} onChange={() => setChoice(o.key)} />
            )}
            <span>
              {o.key}) {o.text}
            </span>
          </label>
        ))}
      </fieldset>
      {save.error && <ErrorNote error={save.error} />}
      <div className="row">
        <button
          type="submit"
          className="btn primary"
          disabled={!chosen || save.isPending}
          title={`Check my answer · ${SAVE_KEY}`}
          aria-keyshortcuts={SAVE_KEY_ARIA}
        >
          Check my answer
        </button>
        <button type="button" className="guess-toggle" aria-pressed={guess} disabled={!chosen || save.isPending} onClick={() => setGuess(!guess)}>
          I guessed
        </button>
        {!chosen && (
          <button type="button" className="btn ghost" disabled={save.isPending} onClick={() => save.mutate("dont_know")}>
            I don't know
          </button>
        )}
      </div>
      <p className="tiny muted" style={{ margin: 0 }}>
        RecallSpring checks this at once. A guess never counts as known.
      </p>
    </form>
  );
}

function Summary({ run, title, onOpen }: { run: ReviewRunView; title: string; onOpen: (p: number) => void }) {
  const answered = run.items.filter((i) => i.answer?.kind === "answer" && i.question_type === "open").length;
  const left = run.total - run.answered;
  const g = useGrading().data;
  const gradingNow = run.items.filter((i) => beingGraded(i.answer, g)).length;
  const graded = run.items.filter((i) => i.question_type === "open" && i.answer?.kind === "answer" && i.answer.grade !== null).length;
  const from = run.items.map((i) => (i.answer ? feedbackFrom(i.answer) : null)).find(Boolean);
  return (
    <>
      <PageHead title={left === 0 ? "Review done" : `Review ${title}`} />
      <p className="review-run-sum">
        {answered > 0 && gradingNow > 0
          ? `${plural(answered, "answer")} saved. ${gradingNow} being graded with your key; the next review dates follow the grades.`
          : answered > 0 && graded === answered
            ? `${plural(answered, "answer")} saved and graded. The next review dates follow the grades.`
            : answered > 0
              ? `${plural(answered, "answer")} saved. Each is waiting for a grade; the next review dates follow the grades.`
              : run.answered > 0
            ? "Nothing to grade: the concepts you did not know come back soon."
            : "No answers yet."}
        {left > 0 && run.open ? ` ${plural(left, "question")} still open.` : ""}
      </p>
      <ul className="review-done">
        {run.items.map((i) => {
          const a = i.answer;
          return (
            <li key={i.position}>
              <button type="button" className="linklike" onClick={() => onOpen(i.position)}>
                {i.term}
              </button>
              {a && i.question_type === "open" && a.kind === "answer" && a.grade !== null ? (
                <GradeChip grade={a.grade} status={a.grade_status} />
              ) : beingGraded(a, g) ? (
                <span className="chip">Grading…</span>
              ) : (
              <span className="muted small">
                {!a
                  ? "Not answered"
                  : a.kind === "dont_know"
                    ? "I don't know"
                    : a.grade !== null && i.question_type !== "open"
                      ? a.grade > 0
                        ? "Correct"
                        : "Not correct"
                      : a.unsure
                        ? "Saved · unsure"
                        : "Saved"}
              </span>
              )}
            </li>
          );
        })}
      </ul>
      {from && <p className="tiny muted grading-from">{from} · AI study feedback, not an exam score</p>}
      <WaitingForGrade courseId={run.course_id} />
      <Without courseId={run.course_id} title={title} without={run.without_question} />
      <p>
        <Link to="/review" className="btn">
          Back to Review
        </Link>
      </p>
    </>
  );
}
