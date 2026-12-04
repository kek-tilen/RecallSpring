import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ApiError, newKey, request } from "../api";
import { AnswerClock, questionOfTarget, watchActivity } from "../answerClock";
import { UNSURE_HINT, plural } from "../format";
import type { QuizView } from "../types";
import { CopyButton } from "./Copy";
import { useAssistant } from "../assistant";
import { MathText } from "./Markdown";
import { OneSwitch, useArrowSteps, useNumberKeys } from "./OneSwitch";
import { useTouch } from "../media";
import { Confirm, ErrorNote } from "./ui";
import { QuestionText, richQuestion } from "./QuestionText";
import { GRADING_REASONS, aboutCost, canGrade, gradesRightAway } from "../grading";
import { keys, useGrading } from "../queries";
import { StudyIn } from "./StudyIn";
import { CodeHint, CodeToggle, useCodeAnswer } from "./CodeAnswer";

type Answer = {
  option?: string | null;
  options?: string[] | null; // ticked, on a select-all question (F2, 2026-12-05)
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

/** Being graded "right away" is assumed this long after submitting; later the button shows again. */
const RIGHT_AWAY_MS = 10 * 60_000;

/**
 * A submitted simulation whose open answers wait for a grade. With grading in the app set up (2026-12-04), the open
 * answers typed in RecallSpring are graded with the learner's own key: one request per answer, the same models,
 * limit and costs as single answers. With "right away" that starts on submit and the page follows it; with "when
 * asked" this button starts it. Otherwise (or for answers with photos) the assistant grades them, as before.
 */
export function AwaitingGrade({ quiz }: { quiz: QuizView }) {
  const g = useGrading().data;
  const touch = useTouch();
  const qc = useQueryClient();
  const [sentAt, setSentAt] = useState<number | null>(null);
  const waiting = quiz.items.filter((i) => i.type === "open" && i.kind === "answer" && i.attempt_id && (i.grade === null || i.grade === undefined));
  const keyable = waiting.filter((i) => i.in_app && i.status === "saved_awaiting_evaluation");
  const failed = keyable.filter((i) => i.evaluation_error);
  const inProgress = waiting.filter((i) => i.status === "evaluating").length;
  const justSubmitted = !!quiz.submitted_at && Date.now() - Date.parse(quiz.submitted_at) < RIGHT_AWAY_MS;
  const following =
    inProgress > 0 ||
    (sentAt !== null && Date.now() - sentAt < RIGHT_AWAY_MS && keyable.length > failed.length) ||
    (gradesRightAway(g) && justSubmitted && keyable.length > failed.length && sentAt === null);
  const withKey = canGrade(g) && keyable.length > 0 && !following;
  useEffect(() => {
    if (!following) return;
    const t = setInterval(() => void qc.invalidateQueries({ queryKey: keys.quiz(quiz.quiz_id) }), 3000);
    return () => clearInterval(t);
  }, [following, qc, quiz.quiz_id]);
  const grade = useMutation({
    mutationFn: () => request<{ queued: number }>("/grading/grade", { json: { attempt_ids: keyable.map((i) => i.attempt_id) } }),
    onSuccess: () => {
      setSentAt(Date.now());
      void qc.invalidateQueries({ queryKey: keys.quiz(quiz.quiz_id) });
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: keys.grading }),
  });
  if (waiting.length === 0) return <AssistantGrade quiz={quiz} />;
  if (!canGrade(g) && !following) return <AssistantGrade quiz={quiz} />;
  const forAssistant = waiting.length - keyable.length - inProgress;
  return (
    <section className="waiting sim-grade" aria-labelledby="sim-grade-title">
      <h2 id="sim-grade-title" className="waiting-title">
        {plural(waiting.length, "open answer")} {waiting.length === 1 ? "waits" : "wait"} for a grade
      </h2>
      <p className="small muted">The points and the next review dates follow the grades.</p>
      {following && (
        <p className="small" role="status" style={{ margin: 0 }}>
          <span className="grading-ring" aria-hidden="true" />
          Being graded with your key… {quiz.items.filter((i) => i.type === "open" && i.kind === "answer").length - waiting.length} of{" "}
          {quiz.items.filter((i) => i.type === "open" && i.kind === "answer").length} graded. You can leave this page.
        </p>
      )}
      {!following && failed.length > 0 && (
        <p className="notice warn small" style={{ margin: 0 }}>
          {plural(failed.length, "answer")} could not be graded. {GRADING_REASONS[failed[0]!.evaluation_error ?? ""] ?? "Grade again later."}
        </p>
      )}
      {withKey && (
        <div className="row" style={{ gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <button type="button" className="btn small primary" disabled={grade.isPending} onClick={() => grade.mutate()}>
            {keyable.length === waiting.length ? "Grade them with my key" : `Grade ${plural(keyable.length, "answer")} with my key`}
          </button>
          {g?.per_answer_usd !== undefined && <span className="tiny muted">{aboutCost(g.per_answer_usd * keyable.length)}</span>}
        </div>
      )}
      {grade.error && <ErrorNote error={grade.error} />}
      {forAssistant > 0 && (
        <p className="small muted" style={{ margin: 0 }}>
          {plural(forAssistant, "answer")} {forAssistant === 1 ? "waits" : "wait"} for your assistant: with photos, or given in its form.
        </p>
      )}
      {!following && !touch && <StudyIn ask={{ label: "Or grade them", message: gradingPrompt(quiz) }} />}
    </section>
  );
}

/** The assistant grades the open answers: the message to paste (before grading in the app, and without a key). */
function AssistantGrade({ quiz }: { quiz: { title: string; quiz_id: string; pending_items?: number } }) {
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
  if (item.type === "multi") return a.options?.length ? (a.guessing ? "guess" : "answered") : "empty";
  if (!(a.text ?? "").trim()) return "empty";
  return a.unsure ? "unsure" : "answered";
}

const isChoice = (item: Item) => item.type === "mcq" && Boolean(item.options);
const isMulti = (item: Item) => item.type === "multi" && Boolean(item.options);
/** A select-all question's points wait until it is answered when they would give the number away (F2). */
const pointsLabel = (item: Item, short: boolean) =>
  item.points_hidden ? (short ? "– pt" : "Points after you answer") : short ? `${item.points} pt` : plural(item.points, "point");

/** Tick or untick one option of a select-all answer, keeping the keys in order. */
export function toggled(options: string[] | null | undefined, key: string): string[] {
  const set = new Set(options ?? []);
  if (set.has(key)) set.delete(key);
  else set.add(key);
  return [...set].sort();
}
/** More options than this is rare; then the number keys are off and the arrows stay (2026-11-30). */
const MAX_NUMBER_KEYS = 9;

/** After a choice moves on, how long Mark as guess stays (mockup `simulation-answering-faster`, 2026-11-29). */
export const GUESS_OFFER_MS = 6000;
/** The pause after a choice before the next question opens, while a line fills under it (0.6 s, 2026-11-29). */
export const MOVE_ON_MS = 600;

type GuessOffer = { qid: string; position: number; option: string };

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
  const grading = useGrading().data;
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
    if (offer && offer.qid !== questionId) dropOffer();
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
    return a && (a.dont_know || a.option || a.options?.length || (a.text ?? "").trim());
  }).length;
  const left = remaining(view.deadline, now);
  const answeredText =
    answered === view.items.length ? `All ${view.items.length} answered` : `${answered} of ${view.items.length} answered`;

  // One at a time while answering: rows with how each question is answered, one open, Previous and Next.
  const [onlyEmpty, setOnlyEmpty] = useState(false);
  const oneOn = Boolean(one?.on) && !needsStart;
  const touch = useTouch();
  const q = one?.q ?? null;
  const markOf = (item: Item) => answerMark(item, answers[item.question_id]);
  // With the filter, a question answered while it is open stays until you move on, so it does not vanish under your hand.
  const shown = oneOn && onlyEmpty ? view.items.filter((i) => markOf(i) === "empty" || String(i.position) === q) : view.items;
  const at = q === null ? -1 : shown.findIndex((i) => String(i.position) === q);
  const firstToOpen = (shown.find((i) => markOf(i) === "empty") ?? shown[0])?.position;
  const openId = shown[at]?.question_id ?? null;
  const moved = useRef(false);
  const oneRef = useRef(one);
  oneRef.current = one;
  const oneOnRef = useRef(oneOn);
  oneOnRef.current = oneOn;

  /*
   * Answering faster (2026-11-29): a choice (or I don't know) opens the next question without an answer after a short
   * pause; a written answer moves on with Next. A choice that moved on offers Mark as guess for a few seconds, right
   * above the question that opened, and waits while it is pointed at or focused.
   */
  const moveOn = useRef<number | undefined>(undefined);
  // While the pause runs, a thin line fills under the choice (or along the card for I don't know): it is moving on.
  const [movingOn, setMovingOn] = useState<{ qid: string; option?: string } | null>(null);
  const [offer, setOffer] = useState<GuessOffer | null>(null);
  const [offerPaused, setOfferPaused] = useState(false);
  const offerClock = useRef<{ id?: number; left: number; since: number; hover: boolean; focus: boolean }>({
    left: 0,
    since: 0,
    hover: false,
    focus: false,
  });
  const dropOffer = () => {
    window.clearTimeout(offerClock.current.id);
    offerClock.current = { left: 0, since: 0, hover: false, focus: false };
    setOffer(null);
    setOfferPaused(false);
  };
  const runOffer = (ms: number) => {
    window.clearTimeout(offerClock.current.id);
    Object.assign(offerClock.current, { id: window.setTimeout(dropOffer, ms), left: ms, since: Date.now() });
  };
  const holdOffer = (what: "hover" | "focus", on: boolean) => {
    const c = offerClock.current;
    c[what] = on;
    if (c.hover || c.focus) {
      if (c.id === undefined) return;
      window.clearTimeout(c.id);
      c.id = undefined;
      c.left = Math.max(1500, c.left - (Date.now() - c.since));
      setOfferPaused(true);
    } else if (c.id === undefined && c.left > 0) {
      runOffer(c.left);
      setOfferPaused(false);
    }
  };
  useEffect(
    () => () => {
      window.clearTimeout(moveOn.current);
      window.clearTimeout(offerClock.current.id);
    },
    [],
  );
  /** Answer a question, and in One at a time open the next one without an answer (after this one, then from the top). */
  function answerAndMoveOn(item: Item, next: Answer) {
    change(item.question_id, next);
    if (!oneOn) return;
    window.clearTimeout(moveOn.current);
    setMovingOn({ qid: item.question_id, option: next.option ?? undefined });
    moveOn.current = window.setTimeout(() => {
      moveOn.current = undefined;
      setMovingOn(null);
      if (!oneOnRef.current) return;
      const now = latest.current;
      const k = view.items.findIndex((i) => i.question_id === item.question_id);
      const after = [...view.items.slice(k + 1), ...view.items.slice(0, k)];
      const target = after.find((i) => answerMark(i, now[i.question_id]) === "empty");
      const a = now[item.question_id];
      if (isChoice(item) && a?.option && !a.dont_know && !a.guessing) {
        setOffer({ qid: item.question_id, position: item.position, option: a.option });
        setOfferPaused(false);
        runOffer(GUESS_OFFER_MS);
      }
      if (target) {
        moved.current = true;
        oneRef.current?.setQ(String(target.position));
      }
    }, MOVE_ON_MS);
  }
  const markGuess = () => {
    if (!offer) return;
    change(offer.qid, { guessing: true });
    dropOffer();
    if (openId) document.getElementById(`q-${openId}`)?.focus();
  };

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
    window.clearTimeout(moveOn.current);
    moveOn.current = undefined;
    setMovingOn(null);
    if (offer) dropOffer();
    moved.current = true;
    one?.setQ(item ? String(item.position) : "0");
  };

  // On a computer, ← and → move between questions.
  useArrowSteps(oneOn, (d) => go(at < 0 ? (d > 0 ? shown[0] : undefined) : shown[at + d]));
  // Keys 1-9 choose an option: of the question that has the focus, or the open one (only with at most 9 options).
  useNumberKeys(!needsStart, (n, from) => {
    const id = from?.closest<HTMLElement>("[data-question-id]")?.dataset.questionId ?? (oneOn ? openId : null);
    const item = view.items.find((i) => i.question_id === id);
    const o =
      item && (isChoice(item) || isMulti(item)) && item.options!.length <= MAX_NUMBER_KEYS ? item.options![n] : undefined;
    if (!item || !o) return false;
    if (isMulti(item)) {
      // A tick never moves on: several options can be right; Next does (F2).
      change(item.question_id, { options: toggled(answers[item.question_id]?.options, o.key), dont_know: false });
      if (!oneOn) document.querySelector<HTMLInputElement>(`input[name="${item.question_id}"][value="${o.key}"]`)?.focus();
      return true;
    }
    answerAndMoveOn(item, { option: o.key, dont_know: false });
    if (!oneOn) document.querySelector<HTMLInputElement>(`input[name="${item.question_id}"][value="${o.key}"]`)?.focus();
    return true;
  });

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

  function question(item: Item, mark?: AnswerMark) {
    const a = answers[item.question_id] ?? {};
    const numberKeys = !touch && (isChoice(item) || isMulti(item)) && item.options!.length <= MAX_NUMBER_KEYS;
    return (
      <div key={item.question_id} className="quiz-q" data-question-id={item.question_id}>
        <div className="row quiz-q-head" style={{ justifyContent: "space-between", alignItems: "baseline" }}>
          <strong id={`q-${item.question_id}`} tabIndex={oneOn ? -1 : undefined}>
            {richQuestion(item.prompt) ? <><span className="sr-only">Question </span>{item.position}.</> : <>{item.position}. <MathText text={item.prompt} /></>}
          </strong>
          {mark ? (
            // One at a time: the open question is one card, with how it is answered in its heading.
            <span className="row nowrap" style={{ gap: 8 }}>
              <span className={`answer-mark ${mark}`}>{MARK_LABEL[mark]}</span>
              <span className="tiny muted">{pointsLabel(item, true)}</span>
            </span>
          ) : (
            <span className="small muted nowrap">{pointsLabel(item, false)}</span>
          )}
        </div>
        {richQuestion(item.prompt) && <QuestionText text={item.prompt} className="quiz-q-text" />}
        {isMulti(item) ? (
          <fieldset aria-labelledby={`q-${item.question_id}`} aria-describedby={`sel-${item.question_id}`}>
            <p className="small muted row" id={`sel-${item.question_id}`} style={{ justifyContent: "space-between" }}>
              <span>{item.select ? <>Select <strong>{item.select}</strong>.</> : "Select all that apply."}</span>
              {item.select ? (
                <span className="tiny" aria-live="polite">
                  {(a.options ?? []).length} of {item.select} selected
                </span>
              ) : null}
            </p>
            {item.options!.map((o, n) => (
              <label key={o.key} className="choice">
                <input
                  type="checkbox"
                  name={item.question_id}
                  value={o.key}
                  aria-keyshortcuts={numberKeys ? String(n + 1) : undefined}
                  checked={(a.options ?? []).includes(o.key) && !a.dont_know}
                  onChange={() =>
                    change(item.question_id, { options: toggled(a.dont_know ? [] : a.options, o.key), dont_know: false })
                  }
                />
                <span>
                  <strong>{o.key}</strong> <MathText text={o.text} />
                </span>
              </label>
            ))}
            {numberKeys && (
              <p className="tiny muted choice-keys" aria-hidden="true">
                Keys 1-{item.options!.length} tick
              </p>
            )}
          </fieldset>
        ) : item.type === "mcq" && item.options ? (
          <fieldset aria-labelledby={`q-${item.question_id}`}>
            {item.options.map((o, n) => (
              <label key={o.key} className="choice">
                {movingOn?.qid === item.question_id && movingOn.option === o.key && (
                  <span className="move-on-line" aria-hidden="true" />
                )}
                <input
                  type="radio"
                  name={item.question_id}
                  value={o.key}
                  aria-keyshortcuts={numberKeys ? String(n + 1) : undefined}
                  checked={a.option === o.key && !a.dont_know}
                  onChange={() => answerAndMoveOn(item, { option: o.key, dont_know: false })}
                />
                <span>
                  <strong>{o.key}</strong> <MathText text={o.text} />
                </span>
              </label>
            ))}
            {numberKeys && (
              <p className="tiny muted choice-keys" aria-hidden="true">
                Keys 1-{item.options.length} choose
              </p>
            )}
          </fieldset>
        ) : (
          <OpenAnswer
            prompt={item.prompt}
            value={a.text ?? ""}
            labelledBy={`q-${item.question_id}`}
            disabled={!!a.dont_know}
            onText={(text) => change(item.question_id, { text, dont_know: false })}
          />
        )}
        <div className="row" style={{ gap: 14, flexWrap: "wrap" }}>
          {item.type === "open" && !a.dont_know && (a.text ?? "").trim() ? (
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
                  (e.target.checked ? answerAndMoveOn : (it: Item, n: Answer) => change(it.question_id, n))(item, {
                    dont_know: e.target.checked,
                    ...(e.target.checked ? { option: null, options: null, guessing: false, unsure: false } : {}),
                  })
                }
              />
              I don't know
            </label>
          )}
          {(item.type === "mcq" || item.type === "multi") && (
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

  // Where Mark as guess shows: right above the question that opened, or under the one answered when nothing opened.
  const offerAt = offer ? shown.findIndex((i) => i.question_id === offer.qid) : -1;
  const offerPlace: "inline" | "above" | "top" | "below" | null =
    !offer || !oneOn
      ? null
      : openId === offer.qid
        ? "below"
        : at < 0
          ? null
          : offerAt >= 0 && offerAt === at - 1
            ? "inline"
            : offerAt >= 0
              ? "above"
              : "top";
  const offerHold = {
    onPointerEnter: () => holdOffer("hover", true),
    onPointerLeave: () => holdOffer("hover", false),
    onFocus: () => holdOffer("focus", true),
    onBlur: () => holdOffer("focus", false),
  };
  const guessButton = offer && (
    <button type="button" className="guess-offer-btn" onClick={markGuess} aria-label={`Mark question ${offer.position} as a guess`}>
      Mark as guess
    </button>
  );
  const guessStrip = (where: "above" | "top" | "below") =>
    offer && (
      <div className={`guess-offer guess-strip ${where}${offerPaused ? " paused" : ""}`} {...offerHold}>
        <span>
          {offer.position}: {offer.option} saved
        </span>
        {guessButton}
        <span className="guess-time" aria-hidden="true" />
      </div>
    );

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
              if (isOpen) {
                return (
                  <li key={i.question_id} className="open">
                    {offerPlace === "above" && guessStrip("above")}
                    <div className="sim-open">
                      {offerPlace === "top" && guessStrip("top")}
                      {question(i, m)}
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
                      {!isChoice(i) && k < shown.length - 1 && (
                        // On a phone a written answer moves on with one wide Next (a choice moves on by itself).
                        <button type="button" className="btn primary qf-next-wide" onClick={() => go(shown[k + 1])}>
                          Next ›
                        </button>
                      )}
                      {movingOn?.qid === i.question_id && !movingOn.option && <span className="move-on-line" aria-hidden="true" />}
                    </div>
                    {offerPlace === "below" && guessStrip("below")}
                  </li>
                );
              }
              if (offerPlace === "inline" && offer?.qid === i.question_id) {
                return (
                  <li key={i.question_id}>
                    <div className={`sim-row sim-row-offer guess-offer${offerPaused ? " paused" : ""}`} {...offerHold}>
                      <button type="button" className="sim-row-hit" aria-expanded={false} onClick={() => go(i)}>
                        <span className="sim-row-n">{i.position}.</span>
                        <span className="sim-row-q">{i.prompt}</span>
                      </button>
                      <span className="guess-offer-pair">
                        <span className="guess-offer-what">{offer.option}</span>
                        {guessButton}
                      </span>
                      <span className="tiny muted sim-row-p">{pointsLabel(i, true)}</span>
                      <span className="guess-time" aria-hidden="true" />
                    </div>
                  </li>
                );
              }
              return (
                <li key={i.question_id}>
                  <button type="button" className="sim-row" aria-expanded={false} onClick={() => go(i)}>
                    <span className="sim-row-n">{i.position}.</span>
                    <span className="sim-row-q">{i.prompt}</span>
                    <span className={`answer-mark ${m}`}>{MARK_LABEL[m]}</span>
                    <span className="tiny muted sim-row-p">{pointsLabel(i, true)}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      ) : (
        view.items.map((i) => question(i))
      )}
      <span className="sr-only" role="status" aria-live="polite">
        {offer ? `Question ${offer.position} saved: ${offer.option}. Mark as guess is there for a few seconds.` : ""}
      </span>
      <div className={oneOn ? "sticky-bar qf-one" : "sticky-bar"}>
        <span className="small" role="status" aria-live="polite">
          <span className="qf-status-long">
            {answeredText} ·{" "}
            {draft.isPending ? "Saving…" : saved ? "Draft saved" : answered ? "Unsaved changes" : "Nothing answered yet"}
            {left && <strong style={{ marginLeft: 8 }}>{left}</strong>}
          </span>
          {oneOn && (
            // On a phone the same in fewer words, on two lines next to Submit.
            <span className="qf-status-short">
              <span className="qf-line">{answeredText}</span>
              <span className="qf-line">
                {draft.isPending ? "Saving…" : saved ? "Saved" : answered ? "Not saved" : "Nothing yet"}
                {left && ` · ${left}`}
              </span>
            </span>
          )}
        </span>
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
        After submitting you cannot change your answers. Multiple-choice questions are graded right away;{" "}
        {gradesRightAway(grading)
          ? "the open answers are graded with your key right away."
          : canGrade(grading)
            ? "the open answers are graded with your key or by your assistant when you ask."
            : "your assistant grades the open answers when you ask it to."}
        {submit.error && <ErrorNote error={submit.error} />}
      </Confirm>
    </form>
  );
}

/** An open answer in a simulation: Text or Code (2026-12-04), saved exactly as typed. */
function OpenAnswer({
  prompt,
  value,
  labelledBy,
  disabled,
  onText,
}: {
  prompt: string;
  value: string;
  labelledBy: string;
  disabled: boolean;
  onText: (text: string) => void;
}) {
  const codeBox = useCodeAnswer(prompt, onText);
  return (
    <div className="stack" style={{ gap: 4 }}>
      <span className="row answer-head">
        <span className="small muted">Your answer</span>
        <CodeToggle code={codeBox.code} onChange={codeBox.setCode} />
      </span>
      <textarea
        rows={codeBox.code ? 8 : 5}
        value={value}
        className={codeBox.className}
        spellCheck={codeBox.spellCheck}
        aria-labelledby={labelledBy}
        onChange={(e) => onText(e.target.value)}
        onKeyDown={codeBox.onKeyDown}
        disabled={disabled}
      />
      <CodeHint code={codeBox.code} />
    </div>
  );
}
