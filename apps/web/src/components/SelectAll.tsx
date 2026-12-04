/**
 * Questions with several correct options, "select all that apply" (F2, mockup `select-all`, approved 2026-12-05):
 * editing a closed question of a simulation, and a course's exam style (scoring rule and count display) with an
 * assistant's suggestion from an old paper. Changes apply to answers from now on; grades keep their rule.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { get, request } from "../api";
import { keys } from "../queries";
import type { CountDisplay, ExamStyle, QuizItemView, SelectAllRule, SelectAllScoring } from "../types";
import { ErrorNote } from "./ui";

export const RULE_LABEL: Record<SelectAllRule, string> = {
  no_penalty: "No penalty",
  penalty: "Wrong ticks subtract",
  voids: "A wrong tick voids the question",
};
const RULE_HELP: Record<SelectAllRule, string> = {
  no_penalty: "Each correct tick counts. Ticking more options than there are correct ones costs one for each extra.",
  penalty: "Each correct tick adds, each wrong tick takes one away; never below 0.",
  voids: "Any wrong tick gives 0. Without one, each correct tick counts.",
};
export const COUNT_LABEL: Record<CountDisplay, string> = { hidden: "Hidden", points: "Via points", shown: "Shown" };
const COUNT_HELP: Record<CountDisplay, string> = {
  hidden: "Each question's points appear only after you answer it, so they do not give the number away.",
  points: "Points are shown as on the paper, one per correct option; you work out how many to tick.",
  shown: '"Select 2" above the options, with a counter.',
};

/** "Wrong ticks subtract, count hidden: 1 right, 1 wrong of 2 → 0 %". */
export function scoringLine(s: SelectAllScoring): string {
  return (
    `${RULE_LABEL[s.rule]}, count ${COUNT_LABEL[s.count_display].toLowerCase()}: ${s.right} right, ${s.wrong} wrong ` +
    `of ${s.correct_options.length} → ${Math.round(s.score * 100)} %`
  );
}

const styleKey = (courseId: string) => ["exam-style", courseId] as const;

export function useExamStyle(courseId: string) {
  return useQuery({ queryKey: styleKey(courseId), queryFn: () => get<ExamStyle>(`/courses/${courseId}/exam-style`) });
}

function Segmented<T extends string>({
  name,
  value,
  choices,
  onChange,
}: {
  name: string;
  value: T;
  choices: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <div className="seg" role="group" aria-label={name}>
      {choices.map(([v, label]) => (
        <button key={v} type="button" aria-pressed={value === v} onClick={() => onChange(v)}>
          {label}
        </button>
      ))}
    </div>
  );
}

/** Edit a closed question of a submitted or open simulation: text, options, correct ones, count display, points. */
export function ClosedEditor({
  quizId,
  courseId,
  item,
  onDone,
}: {
  quizId: string;
  courseId: string;
  item: QuizItemView;
  onDone: () => void;
}) {
  const qc = useQueryClient();
  const style = useExamStyle(courseId);
  const [prompt, setPrompt] = useState(item.prompt);
  const [options, setOptions] = useState((item.options ?? []).map((o) => ({ ...o })));
  const [correct, setCorrect] = useState<string[]>(
    item.type === "multi" ? (item.correct_options ?? []) : item.correct_option ? [item.correct_option] : [],
  );
  const [count, setCount] = useState<CountDisplay | "default">(item.type === "multi" ? (item.count_display ?? "default") : "default");
  const [points, setPoints] = useState(item.points);
  const save = useMutation({
    mutationFn: () =>
      request(`/quizzes/${quizId}/questions/${item.question_id}`, {
        method: "PUT",
        json: {
          prompt,
          options,
          correct_options: correct,
          count_display: count === "default" || correct.length < 2 ? null : count,
          points,
        },
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: keys.quiz(quizId) });
      onDone();
    },
  });
  const courseCount = style.data?.count_display ?? "hidden";
  const effective = count === "default" ? courseCount : count;
  const viaPointsWrong = correct.length > 1 && effective === "points" && points !== correct.length;
  const allCorrect = correct.length === options.length;
  return (
    <form
      className="card stack closed-editor"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <label className="stack small" style={{ gap: 4 }}>
        Question
        <textarea rows={2} value={prompt} onChange={(e) => setPrompt(e.target.value)} maxLength={4000} required />
      </label>
      <div className="small muted">Options · tick every correct one</div>
      {options.map((o, n) => (
        <div key={o.key} className="row closed-editor-opt">
          <strong>{o.key}</strong>
          <input
            style={{ flex: 1, minWidth: 0 }}
            value={o.text}
            aria-label={`Option ${o.key}`}
            maxLength={500}
            required
            onChange={(e) => setOptions(options.map((x, i) => (i === n ? { ...x, text: e.target.value } : x)))}
          />
          <label className="row small">
            <input
              type="checkbox"
              checked={correct.includes(o.key)}
              onChange={(e) =>
                setCorrect(e.target.checked ? [...correct, o.key].sort() : correct.filter((k) => k !== o.key))
              }
            />
            Correct
          </label>
        </div>
      ))}
      <label className="row small">
        Points
        <input
          type="number"
          min={1}
          max={20}
          value={points}
          style={{ width: 80 }}
          onChange={(e) => setPoints(Math.max(1, Math.min(20, Number(e.target.value) || 1)))}
        />
      </label>
      {correct.length > 1 && (
        <div className="stack" style={{ gap: 6 }}>
          <div className="small">
            <strong>Number of correct options</strong>
          </div>
          <Segmented<CountDisplay | "default">
            name="Number of correct options"
            value={count}
            onChange={setCount}
            choices={[
              ["default", `Course default (${COUNT_LABEL[courseCount]})`],
              ["hidden", "Hidden"],
              ["points", "Via points"],
              ["shown", "Shown"],
            ]}
          />
          <p className="tiny muted">{count === "default" ? `Follows the course: ${COUNT_HELP[courseCount]}` : `This question only: ${COUNT_HELP[count]}`}</p>
        </div>
      )}
      {viaPointsWrong && (
        <p className="notice warn small" role="alert">
          Via points needs {correct.length} points (one per correct option); it has {points}. Change the points or the count
          display.
        </p>
      )}
      {correct.length === 0 && <p className="tiny muted">Tick at least one correct option.</p>}
      {allCorrect && <p className="notice warn small">Not every option can be correct.</p>}
      <p className="tiny muted">
        Answers already given keep their grades. With one correct option it is a single-choice question.
      </p>
      {save.error && <ErrorNote error={save.error} />}
      <div className="row" style={{ justifyContent: "flex-end" }}>
        <button type="button" className="btn small ghost" onClick={onDone}>
          Cancel
        </button>
        <button
          type="submit"
          className="btn small primary"
          disabled={save.isPending || correct.length === 0 || allCorrect || viaPointsWrong}
        >
          {save.isPending ? "Saving…" : "Save"}
        </button>
      </div>
    </form>
  );
}

/** The course's exam style, on the course page under Exam style. */
export function ExamStyleCard({ courseId }: { courseId: string }) {
  const qc = useQueryClient();
  const style = useExamStyle(courseId);
  const set = useMutation({
    mutationFn: (body: { rule: SelectAllRule; count_display: CountDisplay }) =>
      request<ExamStyle>(`/courses/${courseId}/exam-style`, { method: "PUT", json: body }),
    onSuccess: (s) => qc.setQueryData(styleKey(courseId), s),
  });
  const dismiss = useMutation({
    mutationFn: () => request<ExamStyle>(`/courses/${courseId}/exam-style/dismiss`, { method: "POST" }),
    onSuccess: (s) => qc.setQueryData(styleKey(courseId), s),
  });
  if (!style.data) return style.error ? <ErrorNote error={style.error} /> : null;
  const s = style.data;
  const pick = (rule: SelectAllRule, count_display: CountDisplay) => set.mutate({ rule, count_display });
  return (
    <section className="card stack" aria-labelledby="exam-style-h">
      <h2 id="exam-style-h">Questions with several correct answers</h2>
      {s.suggestion && (
        <div className="notice warn small stack" style={{ gap: 6 }}>
          <div>
            <strong>Suggested by your assistant</strong>
            {s.suggestion.paper ? <> from the analysis of <em>{s.suggestion.paper}</em></> : null}:{" "}
            {RULE_LABEL[s.suggestion.rule]}, count {COUNT_LABEL[s.suggestion.count_display].toLowerCase()}.
          </div>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {s.suggestion.evidence.map((e, i) => (
              <li key={i}>{e}</li>
            ))}
          </ul>
          <div className="row">
            <button
              type="button"
              className="btn small primary"
              disabled={set.isPending}
              onClick={() => pick(s.suggestion!.rule, s.suggestion!.count_display)}
            >
              Use this
            </button>
            <button type="button" className="btn small ghost" disabled={dismiss.isPending} onClick={() => dismiss.mutate()}>
              Not now
            </button>
          </div>
        </div>
      )}
      <fieldset className="stack" style={{ gap: 8, border: 0, padding: 0, margin: 0 }}>
        <legend className="small">
          <strong>Scoring</strong>
        </legend>
        {(Object.keys(RULE_LABEL) as SelectAllRule[]).map((r) => (
          <label key={r} className="choice">
            <input type="radio" name="select-all-rule" checked={s.rule === r} onChange={() => pick(r, s.count_display)} />
            <span>
              <strong>{RULE_LABEL[r]}</strong>
              <br />
              <span className="small muted">{RULE_HELP[r]}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="stack" style={{ gap: 6 }}>
        <div className="small">
          <strong>Number of correct options</strong>
        </div>
        <Segmented<CountDisplay>
          name="Number of correct options for the course"
          value={s.count_display}
          onChange={(v) => pick(s.rule, v)}
          choices={[
            ["hidden", "Hidden"],
            ["points", "Via points"],
            ["shown", "Shown"],
          ]}
        />
        <p className="tiny muted">{COUNT_HELP[s.count_display]}</p>
      </div>
      {set.error && <ErrorNote error={set.error} />}
      <p className="tiny muted">Changes apply to answers from now on. Grades you already have stay as they were.</p>
    </section>
  );
}
