import { Link } from "react-router";
import { plural } from "../format";
import { READINESS_ORDER, ReadinessMeter } from "../pages/Readiness";
import type { ConceptRow, CourseOverview, ReadinessCounts, ReadinessState } from "../types";

// One bar on the course page, in the exam page's words (course progress, 2026-11-30): it replaces the two unnamed
// bars (study status and knowledge bands). The next kolokvij or exam is counted first; the whole course is one tap
// away. Nothing is stored differently: the states are those of services/readiness.py.

export type ProgressScope = "target" | "course";

export function readinessOf(c: ConceptRow): ReadinessState {
  return c.readiness ?? (c.study_status === "not_studied" ? "not_studied" : "not_practised");
}

/** The concepts the bar counts: the active kolokvij's, or all of them. */
export function scopedConcepts(o: CourseOverview, scope: ProgressScope): ConceptRow[] {
  if (scope === "course" || !o.active_scope) return o.concepts;
  const ids = new Set(o.active_scope);
  return o.concepts.filter((c) => ids.has(c.id));
}

export function countReadiness(rows: ConceptRow[]): ReadinessCounts {
  const counts = Object.fromEntries(READINESS_ORDER.map((s) => [s, 0])) as ReadinessCounts;
  for (const c of rows) counts[readinessOf(c)] += 1;
  return counts;
}

/** Whether a kolokvij is worth a switch: it names fewer concepts than the whole course. */
export function hasTargetScope(o: CourseOverview): boolean {
  return Boolean(o.active_scope && o.active_scope.length < o.concepts.length);
}

export function CourseProgress({
  o,
  scope,
  onScope,
  onCheckFirst,
}: {
  o: CourseOverview;
  scope: ProgressScope;
  onScope: (scope: ProgressScope) => void;
  onCheckFirst?: () => void;
}) {
  const active = o.targets.find((t) => t.id === o.active_target_id);
  const split = hasTargetScope(o);
  const onTarget = split && scope === "target" && active;
  const rows = scopedConcepts(o, onTarget ? "target" : "course");
  const counts = countReadiness(rows);
  const where = onTarget ? `${plural(rows.length, "concept")} on ${active.name}` : `all ${plural(rows.length, "concept")}`;
  // Mostly unstudied and never checked: learnt elsewhere may be quicker to confirm than to learn again.
  const offerCheck = Boolean(onCheckFirst) && rows.length > 0 && counts.not_studied * 2 > rows.length && !rows.some((c) => c.check);
  return (
    <section className="card course-progress" aria-labelledby="course-progress-title">
      <div className="course-progress-head">
        <h2 id="course-progress-title">
          Where you stand <span className="muted">· {where}</span>
        </h2>
        {split && active && (
          <div className="seg" role="group" aria-label="Count">
            <button type="button" aria-pressed={scope === "target"} onClick={() => onScope("target")}>
              {active.name} · {o.active_scope!.length}
            </button>
            <button type="button" aria-pressed={scope === "course"} onClick={() => onScope("course")}>
              Whole course · {o.concepts.length}
            </button>
          </div>
        )}
      </div>
      <ReadinessMeter counts={counts} label="Where you stand" />
      <p className="tiny muted">
        From what you did in RecallSpring: what you studied here and your graded answers. An estimate, not a guarantee of recall.
        {active && (
          <>
            {" "}
            <Link to={`/exams/${active.id}`}>Full readiness</Link>
          </>
        )}
      </p>
      {offerCheck && (
        <div className="course-progress-hint">
          <span>Learnt some of it at lectures or elsewhere? A short check puts what you already know in the background.</span>
          <button type="button" className="btn small" onClick={onCheckFirst}>
            Check first…
          </button>
        </div>
      )}
    </section>
  );
}
