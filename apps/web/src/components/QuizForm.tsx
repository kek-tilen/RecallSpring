import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ApiError, newKey, request } from "../api";
import { AnswerClock, questionOfTarget, watchActivity } from "../answerClock";
import { UNSURE_HINT, plural } from "../format";
import type { QuizView } from "../types";
import { CopyButton } from "./Copy";
import { useAssistant } from "../assistant";
import { MathText } from "./Markdown";
import { OneSwitch } from "./OneSwitch";
import { Confirm, ErrorNote } from "./ui";

type Answer = {
  option?: string | null;
  text?: string | null;
  dont_know?: boolean;
  guessing?: boolean;
  unsure?: boolean; // an open answer the learner marked as unsure (2026-11-26)
  answer_seconds?: number | null; // ADR-014 §3: time on the question, saved with the draft
};

/** Every answer with the time spent on its question, also questions only read so far (their time is kept). */
function withTime(answers: Record<string, Answer>, clock: AnswerClock) {
  const seconds = clock.all();
  const ids = new Set([...Object.keys(answers), ...Object.keys(seconds)]);
  return [...ids].map((question_id) => ({ question_id, ...answers[question_id], answer_seconds: seconds[question_id] ?? null }));
}

export function gradingPrompt(quiz: { title: string; quiz_id: string }): string {
  return `I solved the simulation "${quiz.title}" in RecallSpring (ID ${quiz.quiz_id}). Please grade my open answers and tell me what to repeat.`;
}

/** Shown on a submitted simulation whose open answers still wait for the assistant's grade. */
export function AwaitingGrade({ quiz }: { quiz: { title: string; quiz_id: string; pending_items?: number } }) {
  const a = useAssistant();
  return (
    <div className="notice stack" role="status" style={{ gap: 8 }}>
      <strong>{plural(quiz.pending_items ?? 0, "open answer")} waiting for a grade.</strong>
      <span className="small">
        {a.key === "chatgpt"
          ? "Paste this into Chat with this course picked under Study. Your answers are already saved."
          : `Paste this into a chat of this course, or just tell ${a.name} “check my simulation”. Your answers are already saved.`}
      </span>
      <div className="answer small">{gradingPrompt(quiz)}</div>
      <div className="row">
        <CopyButton text={gradingPrompt(quiz)} label={`Copy message for ${a.name}`} className="btn small primary" />
        <CopyButton text={quiz.quiz_id} label="Copy ID" />
      </div>
    </div>
  );
}

function remaining(deadline: string | null | undefined, now: number): string | null {
  if (!deadline) return null;
  const ms = Date.parse(deadline) - now;
  if (ms <= 0) return "Time is up";
  const m = Math.floor(ms / 60000);
  const s = Math.floor((ms % 60000) / 1000);
  return `${m}:${String(s).padStart(2, "0")} left`;
}

type Item = QuizView["items"][number];

/** How a question is answered so far, shown on its row in One at a time (mockup `simulation-answering`, 2026-11-29). */
export type AnswerMark = "answered" | "guess" | "unsure" | "dont_know" | "empty";

export const MARK_LABEL: Record<AnswerMark, string> = {
  answered: "Answered",
  guess: "Guess",
  unsure: "Unsure",
  dont_know: "I don't know",
  empty: "Not answered",
};

export function answerMark(item: Item, a: Answer | undefined): AnswerMark {
  if (!a) return "empty";
  if (a.dont_know) return "dont_know";
  if (item.type === "mcq" && item.options) return a.option ? (a.guessing ? "guess" : "answered") : "empty";
  if (!(a.text ?? "").trim()) return "empty";
  return a.unsure ? "unsure" : "answered";
}

/**
 * One at a time for the form, owned by the simulation page: the switch (shared with the submitted view) and the open
 * question in the address (?q=<number>, 0 for none; null lets the form open the first question without an answer).
 */
export type OneAtATimeProps = {
  on: boolean;
  onToggle: (on: boolean) => void;
  q: string | null;
  setQ: (q: string | null) => void;
};

/** The simulation form in the web app: the same questions the assistant's form shows, saved as a draft while you work. */
export function QuizForm({ quiz, one }: { quiz: QuizView; one?: OneAtATimeProps }) {
  const qc = useQueryClient();
  const [view, setView] = useState(quiz);
  const [answers, setAnswers] = useState<Record<string, Answer>>(quiz.draft ?? {});
  const [saved, setSaved] = useState<string | null>(quiz.draft_saved_at ?? null);
  const [confirm, setConfirm] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const timer = useRef<number | undefined>(undefined);
  const submitKey = useRef(newKey());
  /*
   * Drafts (2026-11-29): a page may open from an older copy of the simulation, and the assistant's form or another
   * tab saves to the same draft. Each save names the revision it was built on; the server refuses a save over a newer
   * draft, and the form then takes the saved answers and keeps only what was changed here and not saved yet.
   */
  const revision = useRef<number | null>(quiz.draft_revision ?? null);
  const dirty = useRef(new Set<string>());
  const latest = useRef(answers);
  latest.current = answers;
  const [clock] = useState(
    () => new AnswerClock(Object.fromEntries(Object.entries(quiz.draft ?? {}).map(([id, a]) => [id, (a as Answer).answer_seconds]))),
  );
  const started = Boolean(view.opened_at);
  const needsStart = Boolean(view.time_limit_minutes) && !started;

  const open = useMutation({
    mutationFn: () => request<QuizView>(`/quizzes/${quiz.quiz_id}/open`, { method: "POST" }),
    onSuccess: (form) => {
      setView(form);
      if (form.draft_revision !== undefined && (revision.current === null || form.draft_revision > revision.current)) {
        adopt(form.draft ?? {}, form.draft_revision);
      }
    },
  });
  const saveDraft = async ({ current, keepalive }: { current: Record<string, Answer>; keepalive?: boolean }) => {
    const r = await request<{ saved_at: string; revision: number }>(`/quizzes/${quiz.quiz_id}/draft`, {
      method: "POST",
      json: { answers: withTime(current, clock), base_revision: revision.current ?? undefined },
      keepalive,
    });
    revision.current = r.revision;
    // What was sent is saved; a question changed again since stays to be saved.
    for (const id of [...dirty.current]) if (latest.current[id] === current[id]) dirty.current.delete(id);
    // The copy a page opens from has these answers too.
    qc.setQueryData<QuizView>(["quiz", quiz.quiz_id], (old) =>
      old ? { ...old, draft: current, draft_saved_at: r.saved_at, draft_revision: r.revision } : old,
    );
    return r;
  };
  /** The saved draft, with what was changed here and not saved yet on top. */
  const adopt = (server: Record<string, Answer>, rev: number | null) => {
    const merged: Record<string, Answer> = { ...server };
    for (const id of dirty.current) {
      const mine = latest.current[id];
      if (mine) merged[id] = mine;
    }
    revision.current = rev;
    latest.current = merged;
    setAnswers(merged);
    return merged;
  };
  const draft = useMutation({
    mutationFn: saveDraft,
    onSuccess: (r) => setSaved(r.saved_at),
    onError: (e) => {
      if (!(e instanceof ApiError) || e.code !== "draft_changed") return;
      const d = (e.details ?? {}) as { draft?: Record<string, Answer>; revision?: number };
      const merged = adopt(d.draft ?? {}, d.revision ?? null);
      if (dirty.current.size) draft.mutate({ current: merged });
    },
  });
  const sendRef = useRef(saveDraft);
  sendRef.current = saveDraft;
  const submit = useMutation({
    mutationFn: () =>
      request<QuizView>(`/quizzes/${quiz.quiz_id}/submit`, {
        method: "POST",
        key: submitKey.current,
        json: {
          client_request_id: submitKey.current,
          answers: withTime(answers, clock),
        },
      }),
    onMutate: () => {
      window.clearTimeout(timer.current);
      timer.current = undefined;
    },
    onSuccess: (result) => {
      window.clearTimeout(timer.current);
      qc.setQueryData(["quiz", quiz.quiz_id], result);
      one?.setQ(null); // the submitted view opens at the first question without full points
      void qc.invalidateQueries({ queryKey: ["quizzes"] });
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
      void qc.invalidateQueries({ queryKey: ["courses"] });
      setConfirm(false);
    },
  });

  useEffect(() => {
    if (!view.deadline) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [view.deadline]);
  // A newer draft arrived (the page opened from an older copy, or it was saved elsewhere): show its answers.
  useEffect(() => {
    const rev = quiz.draft_revision;
    if (rev === undefined || (revision.current !== null && rev <= revision.current)) return;
    adopt(quiz.draft ?? {}, rev);
  }, [quiz.draft_revision]);
  // Leaving the page, closing the tab or switching apps on a phone saves what is not saved yet, right away.
  useEffect(() => {
    const flush = () => {
      if (timer.current === undefined) return;
      window.clearTimeout(timer.current);
      timer.current = undefined;
      void sendRef.current({ current: latest.current, keepalive: true }).catch(() => undefined);
    };
    const hidden = () => {
      if (document.visibilityState === "hidden") flush();
    };
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("pagehide", flush);
    return () => {
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, []);
  useEffect(() => watchActivity(clock, document, questionOfTarget), [clock]);

  function change(questionId: string, next: Answer) {
    if (!started && !open.isPending) open.mutate();
    const updated = { ...latest.current, [questionId]: { ...latest.current[questionId], ...next } };
    dirty.current.add(questionId);
    latest.current = updated;
    setAnswers(updated);
    setSaved(null);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      timer.current = undefined;
      draft.mutate({ current: latest.current });
    }, 1200);
  }

  const answered = view.items.filter((i) => {
    const a = answers[i.question_id];
    return a && (a.dont_know || a.option || (a.text ?? "").trim());
  }).length;
  const left = remaining(view.deadline, now);

  // One at a time while answering: rows with how each question is answered, one open, Previous and Next.
  const [onlyEmpty, setOnlyEmpty] = useState(false);
  const oneOn = Boolean(one?.on) && !needsStart;
  const q = one?.q ?? null;
  const markOf = (item: Item) => answerMark(item, answers[item.question_id]);
  // With the filter, a question answered while it is open stays until you move on, so it does not vanish under your hand.
  const shown = oneOn && onlyEmpty ? view.items.filter((i) => markOf(i) === "empty" || String(i.position) === q) : view.items;
  const at = q === null ? -1 : shown.findIndex((i) => String(i.position) === q);
  const firstToOpen = (shown.find((i) => markOf(i) === "empty") ?? shown[0])?.position;
  const openId = shown[at]?.question_id ?? null;
  const moved = useRef(false);
  useEffect(() => {
    if (oneOn && q === null && firstToOpen !== undefined) one?.setQ(String(firstToOpen));
    // `one` is a new object on every render, so it stays out of the dependencies.
  }, [oneOn, q, firstToOpen, onlyEmpty]);
  useEffect(() => {
    if (!moved.current || !openId) return;
    moved.current = false;
    // The opened question's heading takes the focus, so it comes into view and a screen reader reads it.
    document.getElementById(`q-${openId}`)?.focus();
  }, [openId]);
  const go = (item: Item | null | undefined) => {
    if (item === undefined) return;
    moved.current = true;
    one?.setQ(item ? String(item.position) : "0");
  };

  if (needsStart) {
    return (
      <div className="card stack">
        <h2>Answer it here</h2>
        <p className="small">
          {plural(view.items.length, "question")} · {view.time_limit_minutes} minutes. The clock starts when you press Start, like in the
          real midterm. Your answers are saved as you type.
        </p>
        {open.error && <ErrorNote error={open.error} />}
        <div>
          <button type="button" className="btn primary" onClick={() => open.mutate()} disabled={open.isPending}>
            Start
          </button>
        </div>
      </div>
    );
  }

  function question(item: Item) {
    const a = answers[item.question_id] ?? {};
    return (
      <div key={item.question_id} className="quiz-q" data-question-id={item.question_id}>
        <div className="row" style={{ justifyContent: "space-between", alignItems: "baseline" }}>
          <strong id={`q-${item.question_id}`} tabIndex={oneOn ? -1 : undefined}>
            {item.position}. <MathText text={item.prompt} />
          </strong>
          <span className="small muted nowrap">{plural(item.points, "point")}</span>
        </div>
        {item.type === "mcq" && item.options ? (
          <fieldset aria-labelledby={`q-${item.question_id}`}>
            {item.options.map((o) => (
              <label key={o.key} className="choice">
                <input
                  type="radio"
                  name={item.question_id}
                  checked={a.option === o.key && !a.dont_know}
                  onChange={() => change(item.question_id, { option: o.key, dont_know: false })}
                />
                <span>
                  <strong>{o.key}</strong> <MathText text={o.text} />
                </span>
              </label>
            ))}
          </fieldset>
        ) : (
          <label>
            <span className="sr-only">Your answer</span>
            <textarea
              rows={5}
              value={a.text ?? ""}
              aria-labelledby={`q-${item.question_id}`}
              onChange={(e) => change(item.question_id, { text: e.target.value, dont_know: false })}
              disabled={a.dont_know}
            />
          </label>
        )}
        <div className="row" style={{ gap: 14, flexWrap: "wrap" }}>
          {item.type !== "mcq" && !a.dont_know && (a.text ?? "").trim() ? (
            // an open answer with text: "Unsure" takes the place of "I don't know"
            <button
              type="button"
              className="guess-toggle"
              aria-pressed={Boolean(a.unsure)}
              title={UNSURE_HINT}
              onClick={() => change(item.question_id, { unsure: !a.unsure })}
            >
              Unsure
            </button>
          ) : (
            <label className="row small muted">
              <input
                type="checkbox"
                checked={Boolean(a.dont_know)}
                onChange={(e) =>
                  change(item.question_id, {
                    dont_know: e.target.checked,
                    ...(e.target.checked ? { option: null, guessing: false, unsure: false } : {}),
                  })
                }
              />
              I don't know
            </label>
          )}
          {item.type === "mcq" && (
            <button
              type="button"
              className="guess-toggle"
              aria-pressed={Boolean(a.guessing)}
              disabled={a.dont_know}
              title="A guess never counts as known, even when it is right"
              onClick={() => change(item.question_id, { guessing: !a.guessing })}
            >
              I'm guessing
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <form
      className="quiz-form"
      onSubmit={(e) => {
        e.preventDefault();
        setConfirm(true);
      }}
    >
      {one && (
        <div className="sim-view-bar">
          {oneOn && (
            <label className="row small sim-only-missed">
              <input
                type="checkbox"
                checked={onlyEmpty}
                onChange={(e) => {
                  setOnlyEmpty(e.target.checked);
                  one.setQ(null);
                }}
              />
              Show only questions without an answer
            </label>
          )}
          <OneSwitch on={one.on} onChange={one.onToggle} />
        </div>
      )}
      {oneOn ? (
        <div className="card">
          {shown.length === 0 && <p className="small muted">Every question has an answer.</p>}
          <ul className="sim-rows" aria-label="Questions">
            {shown.map((i, k) => {
              const isOpen = k === at;
              const m = markOf(i);
              return (
                <li key={i.question_id} className={isOpen ? "open" : undefined}>
                  <button type="button" className="sim-row" aria-expanded={isOpen} onClick={() => go(isOpen ? null : i)}>
                    <span className="sim-row-n">{i.position}.</span>
                    <span className="sim-row-q">{i.prompt}</span>
                    <span className={`answer-mark ${m}`}>{MARK_LABEL[m]}</span>
                    <span className="tiny muted sim-row-p">{i.points} pt</span>
                  </button>
                  {isOpen && (
                    <div className="sim-open">
                      {question(i)}
                      <div className="sim-nav qf-nav-inline">
                        <button type="button" className="btn small" disabled={k === 0} onClick={() => go(shown[k - 1])}>
                          ‹ Previous
                        </button>
                        <span className="tiny muted">
                          {k + 1} of {shown.length}
                        </span>
                        <button
                          type="button"
                          className="btn small primary"
                          disabled={k === shown.length - 1}
                          onClick={() => go(shown[k + 1])}
                        >
                          Next ›
                        </button>
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ) : (
        view.items.map(question)
      )}
      <div className={oneOn ? "sticky-bar qf-one" : "sticky-bar"}>
        {oneOn && (
          <button
            type="button"
            className="btn small qf-nav-bar"
            aria-label="Previous question"
            disabled={at <= 0}
            onClick={() => go(shown[at - 1])}
          >
            ‹
          </button>
        )}
        <span className="small" role="status" aria-live="polite">
          <span className="qf-status-long">
            {answered} of {view.items.length} answered ·{" "}
            {draft.isPending ? "Saving…" : saved ? "Draft saved" : answered ? "Unsaved changes" : "Nothing answered yet"}
            {left && <strong style={{ marginLeft: 8 }}>{left}</strong>}
          </span>
          {oneOn && (
            // On a phone the bar also holds Previous and Next, so it says the same in fewer words.
            <span className="qf-nav-bar qf-status-short">
              {at >= 0 && (
                <span className="qf-line">
                  {at + 1} of {shown.length}
                </span>
              )}
              <span className="qf-line">
                {answered} answered · {draft.isPending ? "Saving…" : saved ? "Saved" : answered ? "Not saved" : "Nothing yet"}
              </span>
              {left && <strong className="qf-line">{left}</strong>}
            </span>
          )}
        </span>
        {oneOn && (
          <button
            type="button"
            className="btn small qf-nav-bar"
            aria-label="Next question"
            disabled={at < 0 || at >= shown.length - 1}
            onClick={() => go(shown[at + 1])}
          >
            ›
          </button>
        )}
        <button type="submit" className="btn primary" disabled={submit.isPending}>
          Submit<span className="qf-long"> simulation</span>
        </button>
      </div>
      {draft.error && !(draft.error instanceof ApiError && draft.error.code === "draft_changed") && <ErrorNote error={draft.error} />}
      <Confirm
        open={confirm}
        title="Submit the simulation?"
        confirmLabel="Submit"
        busy={submit.isPending}
        onConfirm={() => submit.mutate()}
        onClose={() => setConfirm(false)}
      >
        {answered < view.items.length
          ? `${plural(view.items.length - answered, "question")} left empty will count as “I don't know”. `
          : ""}
        After submitting you cannot change your answers. Multiple-choice questions are graded right away; your assistant grades the open
        answers when you ask it to.
        {submit.error && <ErrorNote error={submit.error} />}
      </Confirm>
    </form>
  );
}
