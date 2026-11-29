import { useMutation, useQueryClient } from "@tanstack/react-query";
import { request } from "../api";
import { aboutCost, connectionName, connectionsOf, keyReady } from "../grading";
import { useGrading } from "../queries";
import type { AssessmentDetail, AttemptRow, GradingModel } from "../types";
import { ErrorNote } from "./ui";

/**
 * Grade with my key / Grade again with … (2026-11-29), in an answer's details: an answer typed in RecallSpring can
 * be graded with any of the learner's models, also again. The earlier grade stays; the newest counts.
 *
 * Several connections (2026-11-29): the models are grouped by connection; a connection that is not working is shown,
 * greyed out. Nothing is sent to another connection by itself.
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
  const conns = connectionsOf(g).filter((c) => c.has_key);
  // Graded already: offer the models that did not give the current grade; not graded: the default model.
  const fits = (m: GradingModel) =>
    current ? !(current.evaluator_kind === "ai" && current.model && m.reported_model === current.model) : m.is_default;
  const groups = conns.map((c) => ({ c, models: c.models.filter(fits), ok: c.state === "working" })).filter((x) => x.models.length > 0);
  const offer = groups.flatMap((x) => x.models);
  if (offer.length === 0) return null;
  const busy = grade.isPending ? grade.variables : null;
  const label = (m: GradingModel) =>
    busy?.id === m.id ? `Grading with ${m.model}…` : current ? `Grade again with ${m.model}` : `Grade with ${m.model}`;
  const working = groups.filter((x) => x.ok).flatMap((x) => x.models);
  return (
    <div className="stack grade-with-key" style={{ gap: 6 }}>
      {connectionsOf(g).length > 1 && (current || offer.length > 1) ? (
        <details className="grade-again-menu">
          <summary className="btn small">{busy ? label(busy) : current ? "Grade again with …" : "Grade with …"}</summary>
          <div className="grade-again-list" role="group" aria-label={current ? "Grade again with" : "Grade with"}>
            {groups.map(({ c, models, ok }) => (
              <div key={c.id} className="stack" style={{ gap: 2 }}>
                <div className="tiny muted grading-models-title">{connectionName(c)}</div>
                {models.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    className="grade-again-item"
                    disabled={!ok || grade.isPending}
                    aria-label={label(m)}
                    onClick={() => grade.mutate(m)}
                  >
                    <span>{m.model}</span>
                    <span className="tiny muted">{ok ? aboutCost(m.per_answer_usd) : "Not working"}</span>
                  </button>
                ))}
              </div>
            ))}
          </div>
        </details>
      ) : (
        <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          {offer.slice(0, 3).map((m) => (
            <button key={m.id} type="button" className="btn small" disabled={grade.isPending} onClick={() => grade.mutate(m)}>
              {label(m)}
            </button>
          ))}
          <span className="tiny muted">{aboutCost((working[0] ?? offer[0])!.per_answer_usd)} an answer</span>
        </div>
      )}
      {current && <p className="tiny muted" style={{ margin: 0 }}>The earlier grade stays below; the newest one counts.</p>}
      {grade.error && <ErrorNote error={grade.error} />}
    </div>
  );
}
