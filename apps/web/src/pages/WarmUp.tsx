import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { request } from "../api";
import { MathText } from "../components/Markdown";
import { Async, ErrorNote, PageHead } from "../components/ui";
import { plural } from "../format";
import { keys } from "../queries";
import type { ReviewRunItem, ReviewRunStart, ReviewRunView, SelfCheck } from "../types";
import { ReviewAnswer } from "./Answer";
import { ChoiceAnswer } from "./ReviewRun";
import { QuestionText } from "../components/QuestionText";

/**
 * Exam-day warm-up (2026-12-02): on the day of an exam, up to five short questions on what weighs most on that exam's
 * past papers and what the learner almost has. After each answer the question's key points from the material, then
 * the learner's own self-check (Got it / Partly / Missed it), which is saved with the answer and is never a grade.
 * Answers are ordinary attempts, graded later the usual way. No relearning loop and no "one more" offer.
 */
export function WarmUpPage() {
  const { targetId = "" } = useParams();
  // Every visit asks the server again: it continues today's warm-up, shows it as it ended, or starts one.
  const q = useQuery({
    queryKey: ["warm-up", targetId],
    queryFn: () => request<ReviewRunStart>("/reviews/warm-up", { json: { target_id: targetId } }),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnMount: "always",
    retry: false,
  });
  return (
    <div className="page review-run warm-up">
      <Async q={q} lines={4}>
        {(r) => (r.run ? <WarmUp key={r.run.id} first={r.run} /> : <NothingToWarmUp />)}
      </Async>
    </div>
  );
}

function NothingToWarmUp() {
  return (
    <>
      <PageHead title="Warm-up" />
      <p>Nothing to warm up with yet.</p>
      <p className="muted small">
        This exam has no studied concepts with a short question. Your assistant can still go over it with you.
      </p>
      <p>
        <Link to="/" className="btn">
          Back to Today
        </Link>
      </p>
    </>
  );
}

/** Where to open: an answer still waiting for its self-check, else the next question, else the end. */
function startAt(run: ReviewRunView): number | null {
  const unchecked = run.items.find((i) => i.answer && !i.self_check);
  if (unchecked) return unchecked.position;
  return run.open ? run.next_position : null;
}

function nextOpen(run: ReviewRunView, from: number): number | null {
  const open = run.items.filter((i) => !i.answer).map((i) => i.position);
  return open.find((p) => p > from) ?? open[0] ?? null;
}

function WarmUp({ first }: { first: ReviewRunView }) {
  const qc = useQueryClient();
  const [run, setRun] = useState(first);
  // null = the end
  const [pos, setPos] = useState<number | null>(() => startAt(first));
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: keys.dashboard });
    void qc.invalidateQueries({ queryKey: keys.reviews });
  };
  const end = useMutation({
    mutationFn: () => request<ReviewRunView>(`/reviews/runs/${run.id}/end`, { method: "POST" }),
    onSuccess: (r) => {
      setRun(r);
      setPos(null);
      refresh();
    },
  });
  const item = pos === null ? undefined : run.items[pos];
  const exam = run.target_name ? `${run.target_name} · ${run.course_title}` : run.course_title;
  return (
    <>
      {item && (
        <div className="review-run-top">
          {run.open ? (
            // No confirmation (2026-12-02): the answers so far are kept and nothing stays due because of a warm-up.
            <button type="button" className="linklike muted small" disabled={end.isPending} onClick={() => end.mutate()}>
              <span aria-hidden="true">✕</span> End warm-up
            </button>
          ) : (
            <Link to="/" className="muted small">
              <span aria-hidden="true">✕</span> Back to Today
            </Link>
          )}
          <span className="muted small">
            {item.position + 1} of {run.total}
          </span>
        </div>
      )}
      {end.error && <ErrorNote error={end.error} />}
      {item && (
        <>
          <p className="muted small review-run-what">Warm-up · {exam}</p>
          <ol className="review-dots" aria-label="Questions in this warm-up">
            {run.items.map((i) => (
              <li key={i.position}>
                <button
                  type="button"
                  className={`review-dot ${i.answer ? (i.answer.kind === "dont_know" ? "dont_know" : "saved") : "open"}`}
                  aria-current={i.position === pos ? "step" : undefined}
                  aria-label={`Question ${i.position + 1}: ${i.term}, ${i.answer ? "answered" : "not answered"}`}
                  disabled={!i.answer && !run.open}
                  onClick={() => setPos(i.position)}
                >
                  {i.position + 1}
                </button>
              </li>
            ))}
          </ol>
          <p className="small warm-why">
            <strong>{item.term}</strong>
            {item.papers ? ` · on ${item.papers.on} of ${plural(item.papers.of, "past paper")}` : ""}
          </p>
        </>
      )}
      {item ? (
        !item.answer ? (
          !run.open ? (
            <p className="notice small">This warm-up has ended, so this question was not answered.</p>
          ) : item.question_type !== "open" ? (
            <ChoiceAnswer
              key={item.position}
              run={run}
              item={item}
              onSaved={(r) => {
                setRun(r);
                refresh();
              }}
            />
          ) : (
            <ReviewAnswer
              key={item.position}
              courseId={run.course_id}
              item={item}
              review={{
                runId: run.id,
                position: item.position,
                saveLabel: "Save and check",
                onSaved: (r) => {
                  setRun(r);
                  refresh();
                },
              }}
            />
          )
        ) : (
          <Checked
            item={item}
            runId={run.id}
            onChecked={(r) => {
              setRun(r);
              refresh();
              setPos(r.open ? nextOpen(r, item.position) : null);
            }}
          />
        )
      ) : (
        <End run={run} />
      )}
    </>
  );
}

const CHECKS: [SelfCheck, string][] = [
  ["got_it", "Got it"],
  ["partly", "Partly"],
  ["missed", "Missed it"],
];

/** After an answer: the key points from the material, then how it went in the learner's own view. */
function Checked({ item, runId, onChecked }: { item: ReviewRunItem; runId: string; onChecked: (r: ReviewRunView) => void }) {
  const a = item.answer!;
  const check = useMutation({
    mutationFn: (value: SelfCheck) =>
      request<ReviewRunView>(`/reviews/runs/${runId}/items/${item.position}/self-check`, { json: { self_check: value } }),
    onSuccess: onChecked,
  });
  const points = item.key_points ?? [];
  const sources = item.sources ?? [];
  const correct = item.question_type !== "open" && a.kind === "answer" && a.grade !== null ? a.grade > 0 : null;
  return (
    <div className="card stack review-answered" style={{ gap: 10 }}>
      <QuestionText text={item.prompt} style={{ margin: 0, fontWeight: 600 }} />
      {a.kind === "dont_know" ? (
        <p className="tiny muted" style={{ margin: 0 }}>
          You said you don't know.
        </p>
      ) : item.question_type === "open" ? (
        <div className="chat-form-answer pre" aria-label="Your answer">
          {a.answer_text || "(photos only)"}
        </div>
      ) : correct !== null ? (
        <p className="small" style={{ margin: 0 }}>
          {item.question_type === "multi"
            ? a.scoring && a.scoring.score >= 1
              ? "Correct."
              : `You ticked ${(a.selected_options ?? []).join(", ") || "nothing"}; the correct options are ${(a.correct_options ?? []).join(", ")}.`
            : correct
              ? "Correct."
              : `Not correct: the answer is ${a.correct_option}.`}
        </p>
      ) : null}
      <section className="warm-points" aria-label="Key points from your material">
        <h2 className="small">Key points from your material</h2>
        {points.length > 0 ? (
          <ul>
            {points.map((p, n) => (
              <li key={n}>
                <MathText text={p} />
              </li>
            ))}
          </ul>
        ) : (
          <p className="small muted">No key points are saved with this question.</p>
        )}
        {sources.length > 0 && <p className="tiny muted">{sources.join(" · ")}</p>}
      </section>
      <div role="group" aria-label="How did it go?" className="warm-check">
        <span className="small">How did it go?</span>
        {CHECKS.map(([value, label]) => (
          <button
            key={value}
            type="button"
            className={item.self_check === value ? "btn primary small" : "btn small"}
            aria-pressed={item.self_check === value}
            disabled={check.isPending}
            onClick={() => check.mutate(value)}
          >
            {label}
          </button>
        ))}
      </div>
      <p className="tiny muted" style={{ margin: 0 }}>
        Your own view, not a grade. The answer is graded later the usual way.
      </p>
      {check.error && <ErrorNote error={check.error} />}
    </div>
  );
}

function End({ run }: { run: ReviewRunView }) {
  const checked = run.items.filter((i) => i.self_check);
  const solid = checked.filter((i) => i.self_check === "got_it").length;
  const partly = run.items.filter((i) => i.self_check === "partly").map((i) => i.term);
  const missed = run.items.filter((i) => i.self_check === "missed").map((i) => i.term);
  const answered = run.items.filter((i) => i.answer).length;
  return (
    <>
      <PageHead title={answered > 0 ? "Warmed up. Good luck." : "Good luck."} />
      {checked.length > 0 && (
        <p>
          {solid} of {answered} felt solid.
        </p>
      )}
      {partly.length > 0 && <p className="small">Partly: {partly.join(", ")}.</p>}
      {missed.length > 0 && <p className="small">Missed: {missed.join(", ")}.</p>}
      <p className="small muted">
        {answered > 0 ? "Your answers are saved and will be graded as usual. " : ""}Nothing more is planned for this exam today.
      </p>
      <p>
        <Link to="/" className="btn primary">
          Back to Today
        </Link>
      </p>
    </>
  );
}
