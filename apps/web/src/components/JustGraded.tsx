import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router";
import { get } from "../api";
import { clearJustGraded } from "../grading";
import type { AttemptRow } from "../types";
import { GradeChip } from "./ui";

/** The attempts list Results › Answers shows (the same query, so a grade appears in both at once). */
export const useAllAttempts = () =>
  useQuery({ queryKey: ["attempts", "all"], queryFn: () => get<AttemptRow[]>("/attempts", { limit: 200 }) });

/** The first sentence of the feedback, for one line. */
export function firstLine(text: string | null | undefined, max = 90): string {
  if (!text) return "";
  const first = text.split(/(?<=[.!?])\s/)[0] ?? text;
  return first.length <= max ? first : `${first.slice(0, max - 1).trimEnd()}…`;
}

/**
 * Graded just now (2026-11-29): after "Grade them with my key", each answer with its grade and the first line of
 * the feedback; a row opens it in Results › Answers. Stays until Done or the next day (this browser only).
 */
export function JustGraded({ ids, onDone }: { ids: string[]; onDone: () => void }) {
  const q = useAllAttempts();
  const navigate = useNavigate();
  if (ids.length === 0) return null;
  const rows = (q.data ?? []).filter((a) => ids.includes(a.attempt_id) && a.grade !== null);
  if (rows.length === 0) return null;
  const models = [...new Set(rows.map((a) => a.grader?.model).filter(Boolean))];
  return (
    <section className="just-graded" aria-labelledby="just-graded-title">
      <div className="row just-graded-head">
        <h2 id="just-graded-title" className="waiting-title">
          Graded just now
        </h2>
        <button
          type="button"
          className="linklike small"
          onClick={() => {
            clearJustGraded();
            onDone();
          }}
        >
          Done
        </button>
      </div>
      <ul className="just-graded-list">
        {rows.map((a) => (
          <li key={a.attempt_id}>
            <button
              type="button"
              className="just-graded-row"
              onClick={() => navigate(`/simulations?view=answers&open=${a.attempt_id}`)}
            >
              <span className="just-graded-what">
                <span>{a.question}</span>
                {a.feedback && <span className="muted small">{firstLine(a.feedback)}</span>}
              </span>
              <GradeChip grade={a.grade} status={a.assessment_status} />
            </button>
          </li>
        ))}
      </ul>
      <p className="tiny muted" style={{ margin: 0 }}>
        {models.length > 0 && `Graded with ${models.join(", ")} · `}AI study feedback, not an exam score ·{" "}
        <Link to="/simulations?view=answers">All answers</Link>
      </p>
    </section>
  );
}
