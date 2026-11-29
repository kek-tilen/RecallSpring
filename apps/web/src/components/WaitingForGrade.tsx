import { useAssistant } from "../assistant";
import { plural } from "../format";
import { useTouch } from "../media";
import { useWaitingAnswers } from "../queries";
import type { WaitingAnswers } from "../types";
import { StudyIn, gradeMessage } from "./StudyIn";

/**
 * "N answers waiting for a grade" with Grade my answers in… (UI direction, 2026-11-27): answers saved in the app wait
 * for an assistant's grade; until then their next review date stays open. Nothing shows when none wait.
 *
 * 2026-11-28: all of them in one go stays the default; when they come from several courses, each course can also be
 * graded on its own (in its study folder), folded below.
 */
export function WaitingForGrade({ courseId }: { courseId?: string }) {
  const w = useWaitingAnswers(courseId).data;
  const touch = useTouch();
  const a = useAssistant();
  if (!w?.total) return null;
  const courses = byCourse(w);
  return (
    <section className="waiting" aria-labelledby={`waiting-${courseId ?? "all"}`}>
      <h2 id={`waiting-${courseId ?? "all"}`} className="waiting-title">
        {plural(w.total, "answer")} waiting for a grade
      </h2>
      <p className="small muted">
        Their next review dates are set once they are graded.
        {/* No assistant works from a phone yet (2026-11-29). */}
        {touch && ` Grade them with ${a.name} on your computer.`}
      </p>
      {!touch && <StudyIn ask={{ label: "Grade my answers", message: gradeMessage(w) }} />}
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
