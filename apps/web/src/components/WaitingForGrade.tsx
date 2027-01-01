import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { request } from "../api";
import { useAssistant } from "../assistant";
import { Link } from "react-router";
import { dateTime, plural } from "../format";
import { GRADING_REASONS, aboutCost, addJustGraded, canGrade, justGraded } from "../grading";
import { useTouch } from "../media";
import { useGrading, useWaitingAnswers } from "../queries";
import type { WaitingAnswers } from "../types";
import { JustGraded } from "./JustGraded";
import { QuestionText } from "./QuestionText";
import { StudyIn, gradeMessage } from "./StudyIn";
import { ErrorNote } from "./ui";

/** Stop watching sent answers after this long, whatever happened (the server keeps grading). */
const WATCH_MS = 5 * 60_000;

/**
 * "N answers waiting for a grade" with Grade my answers in… (UI direction, 2026-11-27): answers saved in the app wait
 * for an assistant's grade; until then their next review date stays open. Nothing shows when none wait.
 *
 * 2026-11-28: all of them in one go stays the default; when they come from several courses, each course can also be
 * graded on its own (in its study folder), folded below.
 *
 * 2026-11-29: with grading in the app set up, the answers typed in RecallSpring can be graded with the learner's own
 * key from here, also on the phone; the price is one small grey note. Answers with photos, or given through an
 * assistant, stay with the assistant.
 */
export function WaitingForGrade({ courseId }: { courseId?: string }) {
  // Answers sent with "Grade them with my key", watched until each is graded or has a reason (2026-11-29).
  const [sent, setSent] = useState<{ ids: string[]; at: number } | null>(null);
  const [just, setJust] = useState<string[]>(() => (courseId ? [] : justGraded()));
  const [failed, setFailed] = useState<{ n: number; reason: string } | null>(null);
  const [showAnswers, setShowAnswers] = useState(false);
  const w = useWaitingAnswers(courseId, sent !== null).data;
  const g = useGrading().data;
  const touch = useTouch();
  const a = useAssistant();
  const qc = useQueryClient();
  const open = (w?.items ?? []).filter((i) => i.in_app && i.status === "saved_awaiting_evaluation" && !sent?.ids.includes(i.attempt_id));
  const grading = (w?.items ?? []).filter((i) => i.status === "evaluating").length;
  const withKey = canGrade(g) && open.length > 0;
  const pending = (sent?.ids ?? []).filter((id) => {
    const it = w?.items.find((i) => i.attempt_id === id);
    return !!it && (it.status === "evaluating" || (it.status === "saved_awaiting_evaluation" && !it.evaluation_error));
  });
  const grade = useMutation({
    mutationFn: (ids: string[]) => request<{ queued: number }>("/grading/grade", { json: { attempt_ids: ids } }),
    onSuccess: async (_r, ids) => {
      // Look again first: the server cleared earlier reasons, so the answers now read as waiting to be graded.
      await qc.refetchQueries({ queryKey: ["answers"] });
      setFailed(null);
      setSent({ ids, at: Date.now() });
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: ["settings", "grading"] }),
  });
  useEffect(() => {
    if (!sent || (pending.length > 0 && Date.now() - sent.at < WATCH_MS)) return;
    const items = w?.items ?? [];
    const graded = sent.ids.filter((id) => !items.some((i) => i.attempt_id === id));
    const stuck = items.filter((i) => sent.ids.includes(i.attempt_id) && i.evaluation_error);
    setSent(null);
    setFailed(stuck.length ? { n: stuck.length, reason: stuck[0]?.evaluation_error ?? "" } : null);
    if (graded.length) {
      addJustGraded(graded);
      if (!courseId) setJust(justGraded());
      void qc.invalidateQueries({ queryKey: ["attempts"] });
      void qc.invalidateQueries({ queryKey: ["review-run-view"] });
    }
  }, [sent, pending.length, w, qc, courseId]);
  const card = !courseId && <JustGraded ids={just} onDone={() => setJust([])} />;
  if (!w?.total) return card || null;
  const model = g?.harder_model_id ? null : g?.model;
  const courses = byCourse(w);
  const forAssistant = w.items.filter((i) => !i.in_app).length;
  const done = sent ? sent.ids.length - pending.length : 0;
  return (
    <>
    {card}
    <section className="waiting" aria-labelledby={`waiting-${courseId ?? "all"}`}>
      <h2 id={`waiting-${courseId ?? "all"}`} className="waiting-title">
        {plural(w.total, "answer")} waiting for a grade
      </h2>
      {sent && (
        <div className="waiting-progress" role="status">
          <p className="small" style={{ margin: 0 }}>
            <span className="grading-ring" aria-hidden="true" />
            Grading {plural(sent.ids.length, "answer")}
            {model ? ` with ${model}` : " with your key"}… {done} of {sent.ids.length} done.
          </p>
          <div className="meter grading-meter" aria-hidden="true">
            <span style={{ width: `${Math.round((done / sent.ids.length) * 100)}%`, background: "var(--primary)" }} />
          </div>
          <p className="tiny muted" style={{ margin: 0 }}>
            You can leave this page; grading goes on.
          </p>
        </div>
      )}
      {failed && (
        <p className="notice warn small" style={{ margin: 0 }}>
          {plural(failed.n, "answer")} could not be graded. {GRADING_REASONS[failed.reason] ?? "Grade again later."}
        </p>
      )}
      <p className="small muted">
        Their next review dates are set once they are graded.
        {!sent && grading > 0 && ` ${grading} being graded with your key.`}
        {/* No assistant works from a phone yet (2026-11-29). */}
        {touch && !withKey && ` Grade them with ${a.name} on your computer.`}
      </p>
      {withKey && (
        <div className="row waiting-key" style={{ gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <button
            type="button"
            className="btn small primary"
            disabled={grade.isPending || sent !== null}
            onClick={() => grade.mutate(open.map((i) => i.attempt_id))}
          >
            {open.length === w.total ? "Grade them with my key" : `Grade ${plural(open.length, "answer")} with my key`}
          </button>
          {g?.per_answer_usd !== undefined && <span className="tiny muted">{aboutCost(g.per_answer_usd * open.length)}</span>}
        </div>
      )}
      {grade.error && <ErrorNote error={grade.error} />}
      {withKey && forAssistant > 0 && (
        <p className="small muted" style={{ margin: 0 }}>
          {plural(forAssistant, "answer")} {forAssistant === 1 ? "waits" : "wait"} for your assistant: with photos, or given in a
          conversation with it.
        </p>
      )}
      <div className="row" style={{ gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        {!touch && <StudyIn ask={{ label: withKey ? "Or grade them" : "Grade my answers", message: gradeMessage(w) }} />}
        <button
          type="button"
          className="linklike small"
          aria-expanded={showAnswers}
          aria-controls={`waiting-list-${courseId ?? "all"}`}
          onClick={() => setShowAnswers((v) => !v)}
        >
          {showAnswers ? "Hide answers" : "See answers"}
        </button>
      </div>
      {showAnswers && <WaitingList id={`waiting-list-${courseId ?? "all"}`} w={w} />}
      {!touch && !courseId && courses.length > 1 && (
        <details className="waiting-courses">
          <summary className="small muted">Or one course at a time</summary>
          <ul>
            {courses.map((c) => (
              <li key={c.id}>
                <span>
                  {c.title} <span className="muted small">· {plural(c.part.items.length, "answer")}</span>
                </span>
                <StudyIn course={{ id: c.id, title: c.title }} ask={{ label: `Grade ${c.title}`, message: gradeMessage(c.part, c.title) }} />
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
    </>
  );
}

/**
 * What was sent, read only (2026-12-04): the question, the answer as typed (its spacing kept), Unsure, and a link to
 * the same answer in Results. Changing an answer stays in Review now.
 */
function WaitingList({ id, w }: { id: string; w: WaitingAnswers }) {
  return (
    <ul id={id} className="waiting-list">
      {w.items.map((i) => (
        <li key={i.attempt_id}>
          <div className="waiting-list-head">
            <span className="small muted">
              {i.course_title}
              {i.quiz_id ? " · simulation" : ""}
            </span>
            <span className="tiny muted">{dateTime(i.submitted_at)}</span>
          </div>
          <QuestionText text={i.prompt} className="waiting-list-q small" />
          {i.selected_option ? (
            <div className="waiting-list-a">Option {i.selected_option}</div>
          ) : i.answer ? (
            <div className="waiting-list-a">{i.answer}</div>
          ) : (
            <div className="waiting-list-a muted">Answered with photos only.</div>
          )}
          <div className="row tiny" style={{ gap: 10, marginTop: 4 }}>
            {i.unsure && <span className="chip warn">Unsure</span>}
            <Link to={`/simulations?view=answers&grade=waiting&open=${i.attempt_id}`}>Open in Results</Link>
          </div>
        </li>
      ))}
      {w.total > w.items.length && <li className="tiny muted">And {w.total - w.items.length} more in Results.</li>}
    </ul>
  );
}

/** The listed answers per course, in the order they wait (the oldest course first). */
function byCourse(w: WaitingAnswers): { id: string; title: string; part: WaitingAnswers }[] {
  const out = new Map<string, { id: string; title: string; part: WaitingAnswers }>();
  for (const i of w.items) {
    const c = out.get(i.course_id) ?? { id: i.course_id, title: i.course_title, part: { items: [], total: 0 } };
    c.part.items.push(i);
    c.part.total += 1;
    out.set(i.course_id, c);
  }
  return [...out.values()];
}
