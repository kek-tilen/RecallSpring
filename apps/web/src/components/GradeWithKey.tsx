import { useMutation, useQueryClient } from "@tanstack/react-query";
import { request } from "../api";
import { aboutCost, keyReady } from "../grading";
import { useGrading } from "../queries";
import type { AssessmentDetail, AttemptRow, GradingModel } from "../types";
import { ErrorNote } from "./ui";

/**
 * Grade with my key / Grade again with … (2026-11-29), in an answer's details: an answer typed in RecallSpring can
 * be graded with any of the learner's models, also again. The earlier grade stays; the newest counts.
 */
export function GradeWithKey({ row, current }: { row: AttemptRow; current: AssessmentDetail | undefined }) {
  const g = useGrading().data;
  const qc = useQueryClient();
  const grade = useMutation({
    mutationFn: (m: GradingModel) =>
      request(`/attempts/${row.attempt_id}/grade-again`, { json: { model_id: m.id } }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["attempt", row.attempt_id] });
      void qc.invalidateQueries({ queryKey: ["attempts"] });
      void qc.invalidateQueries({ queryKey: ["answers"] });
      void qc.invalidateQueries({ queryKey: ["settings", "grading"] });
    },
  });
  if (!row.in_app || !keyReady(g)) return null;
  const models = g?.models ?? [];
  // Graded already: offer the models that did not give the current grade; not graded: the default model.
  const offer = current
    ? models.filter((m) => !(current.evaluator_kind === "ai" && current.model && m.reported_model === current.model))
    : models.filter((m) => m.is_default);
  if (offer.length === 0) return null;
  const busy = grade.isPending ? grade.variables : null;
  return (
    <div className="stack grade-with-key" style={{ gap: 6 }}>
      <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        {offer.slice(0, 3).map((m) => (
          <button key={m.id} type="button" className="btn small" disabled={grade.isPending} onClick={() => grade.mutate(m)}>
            {busy?.id === m.id ? `Grading with ${m.model}…` : current ? `Grade again with ${m.model}` : `Grade with ${m.model}`}
          </button>
        ))}
        <span className="tiny muted">{aboutCost(offer[0]!.per_answer_usd)} an answer</span>
      </div>
      {current && <p className="tiny muted" style={{ margin: 0 }}>The earlier grade stays below; the newest one counts.</p>}
      {grade.error && <ErrorNote error={grade.error} />}
    </div>
  );
}
