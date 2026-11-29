import { useMutation, useQueryClient } from "@tanstack/react-query";
import { request } from "../api";
import { useAssistant } from "../assistant";
import { plural } from "../format";
import { aboutCost, canGrade } from "../grading";
import { useTouch } from "../media";
import { useGrading, useWaitingAnswers } from "../queries";
import type { WaitingAnswers } from "../types";
import { StudyIn, gradeMessage } from "./StudyIn";
import { ErrorNote } from "./ui";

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
  const w = useWaitingAnswers(courseId).data;
  const g = useGrading().data;
  const touch = useTouch();
  const a = useAssistant();
  const qc = useQueryClient();
  const open = (w?.items ?? []).filter((i) => i.in_app && i.status === "saved_awaiting_evaluation");
  const grading = (w?.items ?? []).filter((i) => i.status === "evaluating").length;
  const withKey = canGrade(g) && open.length > 0;
  const grade = useMutation({
    mutationFn: () => request<{ queued: number }>("/grading/grade", { json: { attempt_ids: open.map((i) => i.attempt_id) } }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["answers"] });
      void qc.invalidateQueries({ queryKey: ["settings", "grading"] });
    },
  });
  if (!w?.total) return null;
  const courses = byCourse(w);
  const forAssistant = w.items.filter((i) => !i.in_app).length;
  return (
    <section className="waiting" aria-labelledby={`waiting-${courseId ?? "all"}`}>
      <h2 id={`waiting-${courseId ?? "all"}`} className="waiting-title">
        {plural(w.total, "answer")} waiting for a grade
      </h2>
      <p className="small muted">
        Their next review dates are set once they are graded.
        {grading > 0 && ` ${grading} being graded with your key.`}
        {/* No assistant works from a phone yet (2026-11-29). */}
        {touch && !withKey && ` Grade them with ${a.name} on your computer.`}
      </p>
      {withKey && (
        <div className="row waiting-key" style={{ gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <button type="button" className="btn small primary" disabled={grade.isPending} onClick={() => grade.mutate()}>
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
      {!touch && <StudyIn ask={{ label: withKey ? "Or grade them in" : "Grade my answers", message: gradeMessage(w) }} />}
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
