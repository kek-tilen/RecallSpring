import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { get, newKey, request } from "../api";
import { Async, Card, Confirm, Empty, ErrorNote, Modal, PageHead } from "../components/ui";
import { dateLabel, daysFromToday, plural, shortDay } from "../format";
import { courseTitles, factKeys, keys, useCourseFacts, useCourses, useReviews } from "../queries";
import type { ConceptRow, CourseFacts, Fact, FactOutcome, FactRound, FactRoundItem, FactsSummary } from "../types";

/*
 * Facts (ADR-015, 2026-11-29): things to learn by heart. A round asks them here and checks the typed answer without a
 * model; RecallSpring decides when each comes back (FSRS-6, more often before an exam). Facts never count toward a
 * concept's grade.
 */

/** "in 9 days", "tomorrow" for when a fact comes back. */
function comesBack(day: string): string {
  const n = daysFromToday(day);
  if (n <= 0) return "today";
  if (n === 1) return "tomorrow";
  return `in ${n} days`;
}

/** "Facts · 9 due · 3 new · ~3 min" for Review and the course. */
export function factsWords(s: { due: number; new_today: number; minutes: number }): string {
  return ["Facts", s.due ? `${s.due} due` : "", s.new_today ? `${s.new_today} new` : "", s.minutes ? `~${s.minutes} min` : ""]
    .filter(Boolean)
    .join(" · ");
}

// ---------------------------------------------------------------- a round

type Step = "show" | "ask" | "result";

interface Turn {
  item: FactRoundItem;
  /** asked again in this round after a miss */
  again: boolean;
}

interface Tally {
  first: number;
  later: number;
  shown: number;
}

function useRound(courseId: string) {
  return useQuery({
    queryKey: factKeys.round(courseId),
    queryFn: () => get<FactRound>(`/courses/${courseId}/facts/round`),
    // a round is fixed once it starts: a refetch would reshuffle it under the learner
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    gcTime: 0,
  });
}

/** "5 of 8": the facts reached so far (a miss asked again does not add one); the bar fills as facts are got. */
function Progress({ at, done, total, extra }: { at: number; done: number; total: number; extra?: string }) {
  return (
    <div className="fact-progress">
      <span>
        {Math.min(at, total)} of {total}
      </span>
      <span className="fact-progress-bar" role="progressbar" aria-label="Facts done" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done}>
        <i style={{ width: `${total ? Math.round((100 * done) / total) : 0}%` }} />
      </span>
      {extra && <span>{extra}</span>}
    </div>
  );
}

function Sources({ list }: { list: string[] }) {
  return list.length ? <div className="fact-src">{list.join(" · ")}</div> : null;
}

/** One fact: shown first when new, then asked from memory; a miss comes back later in the same round. */
function FactTurn({
  turn,
  newNo,
  newTotal,
  onDone,
}: {
  turn: Turn;
  newNo: number;
  newTotal: number;
  onDone: (o: FactOutcome, passed: boolean) => void;
}) {
  const { item } = turn;
  const [step, setStep] = useState<Step>(item.new && !turn.again ? "show" : "ask");
  const [text, setText] = useState("");
  const [outcome, setOutcome] = useState<FactOutcome | null>(null);
  const key = useRef(newKey()); // the same answer sent again (e.g. after a network error) is saved once
  const askedAt = useRef(Date.now());
  const input = useRef<HTMLInputElement>(null);
  const next = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (step === "ask") {
      askedAt.current = Date.now();
      input.current?.focus();
    }
  }, [step]);
  const decided = outcome?.decided ?? false;
  useEffect(() => {
    if (step === "result" && decided) next.current?.focus();
  }, [step, decided]);
  const seconds = () => Math.min(3600, Math.max(1, Math.round((Date.now() - askedAt.current) / 1000)));
  const send = useMutation({
    mutationFn: (mode: "typed" | "shown") =>
      request<FactOutcome>(`/facts/${item.fact_id}/answers`, {
        method: "POST",
        json: { client_request_id: key.current, mode, text: mode === "typed" ? text : "", answer_seconds: seconds() },
      }),
    onSuccess: (o) => {
      setOutcome(o);
      setStep("result");
    },
  });
  const decide = useMutation({
    mutationFn: (decision: "right" | "wrong") =>
      request<FactOutcome>(`/facts/answers/${outcome!.answer_id}/decision`, { method: "POST", json: { decision } }),
    onSuccess: (o) => setOutcome(o),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (text.trim() && !send.isPending) send.mutate("typed");
  };
  const kind = step === "show" ? "New fact" : outcome?.mode === "shown" ? "Answer shown" : "From memory";
  const waiting = outcome !== null && !outcome.decided;
  return (
    <div className="fact-card" aria-live="polite">
      <div className="fact-kind">
        <span>{kind}</span>
        {step === "show" && newTotal > 1 && (
          <span>
            {newNo} of {newTotal} new
          </span>
        )}
        {turn.again && step !== "show" && <span>Again</span>}
      </div>
      <p className="fact-q" id="fact-q">
        {item.prompt}
      </p>
      {step === "show" && (
        <>
          <div className="fact-a">{item.answer}</div>
          <Sources list={item.sources} />
          <p className="tiny muted">Read it once. It asks you right after.</p>
          <div className="fact-btns">
            <button type="button" className="btn primary" autoFocus onClick={() => setStep("ask")}>
              Got it
            </button>
          </div>
        </>
      )}
      {step === "ask" && (
        <form onSubmit={submit}>
          <input
            ref={input}
            className="fact-in"
            type="text"
            aria-labelledby="fact-q"
            value={text}
            maxLength={300}
            onChange={(e) => setText(e.target.value)}
            inputMode={item.numeric ? "numeric" : "text"}
            autoComplete="off"
            autoCapitalize="off"
            autoCorrect="off"
            spellCheck={false}
            enterKeyHint="done"
          />
          <div className="fact-btns">
            <button type="submit" className="btn primary" disabled={!text.trim() || send.isPending}>
              Check
            </button>
          </div>
          <button type="button" className="linklike fact-show" disabled={send.isPending} onClick={() => send.mutate("shown")}>
            Show answer
          </button>
          {send.error && <ErrorNote error={send.error} />}
        </form>
      )}
      {step === "result" && outcome && (
        <>
          {outcome.mode === "typed" && <div className="fact-in done">{outcome.written}</div>}
          {outcome.mode === "shown" && (
            <>
              <div className="fact-a">{outcome.answer}</div>
              <Sources list={item.sources} />
            </>
          )}
          {outcome.result === "close" && waiting && (
            <div className="fact-res close">
              Close: <b>{outcome.answer}</b>. Does it count?
            </div>
          )}
          {outcome.decided && outcome.passed && (
            <div className="fact-res ok">
              <b>Right.</b> {outcome.answer}
              {outcome.accepted.length > 0 && <span className="muted"> (also {outcome.accepted.join(", ")})</span>}
            </div>
          )}
          {outcome.decided && !outcome.passed && (
            <div className="fact-res no">
              <b>Not this time:</b> {outcome.answer}.
              {outcome.mode === "typed" && outcome.written.trim() && <> You wrote {outcome.written.trim()}.</>}
            </div>
          )}
          {outcome.decided && !outcome.passed && outcome.mode === "typed" && <Sources list={item.sources} />}
          {waiting ? (
            <div className="fact-btns">
              <button type="button" className="btn" disabled={decide.isPending} onClick={() => decide.mutate("wrong")}>
                {outcome.mode === "shown" ? "Didn't know" : "Count as wrong"}
              </button>
              <button type="button" className="btn primary" disabled={decide.isPending} onClick={() => decide.mutate("right")}>
                {outcome.mode === "shown" ? "Knew it" : "Count as right"}
              </button>
            </div>
          ) : (
            <div className="fact-btns">
              <button ref={next} type="button" className="btn primary" onClick={() => onDone(outcome, !!outcome.passed)}>
                Next
              </button>
            </div>
          )}
          {decide.error && <ErrorNote error={decide.error} />}
          <p className="tiny muted fact-after">
            {waiting
              ? outcome.mode === "shown"
                ? "Be strict: if you would not have written it, it is Didn't know."
                : "Your choice is saved with the answer."
              : outcome.passed
                ? outcome.counted && outcome.next_due_on
                  ? `Next ${comesBack(outcome.next_due_on)}.`
                  : "It already counted today; this try helps you remember it."
                : "It comes back later in this round, until you get it once."}
          </p>
        </>
      )}
    </div>
  );
}

function RoundDone({
  courseId,
  title,
  count,
  started,
  tally,
  nextDays,
  summary,
  newCount,
  onAnother,
}: {
  courseId: string;
  title: string;
  count: number;
  started: number;
  tally: Tally;
  nextDays: string[];
  summary: FactsSummary;
  /** new facts in this round: they are "learning" until remembered on a later day (2026-11-30) */
  newCount: number;
  onAnother: () => void;
}) {
  const reviews = useReviews();
  const after = useCourseFacts(courseId); // refreshed when the round ends
  const fresh = after.isFetching ? undefined : after.data?.summary;
  const left = fresh ? fresh.due + fresh.new_today : 0;
  const conceptsDue = (reviews.data?.items ?? []).some((i) => i.course_id === courseId && i.is_due);
  const minutes = Math.max(1, Math.round((Date.now() - started) / 60000));
  const byDay = new Map<string, number>();
  for (const d of nextDays) byDay.set(d, (byDay.get(d) ?? 0) + 1);
  const soon = [...byDay.entries()].sort(([a], [b]) => a.localeCompare(b)).slice(0, 2);
  const when = soon.length ? `Next: ${soon.map(([d, n]) => `${n} ${comesBack(d)}`).join(" · then ")}.` : "";
  const exam = summary.pace.exam;
  return (
    <div className="fact-card">
      <div className="fact-kind">
        <span>{title} · facts · round done</span>
      </div>
      <p className="fact-q">
        {plural(count, "fact")} in {plural(minutes, "minute")}
      </p>
      <div className="fact-stats">
        <span>
          <b>{tally.first}</b>first time
        </span>
        <span>
          <b>{tally.later}</b>after another try
        </span>
        <span>
          <b>{tally.shown}</b>shown
        </span>
      </div>
      <p className="tiny muted">
        {when}
        {exam ? ` ${exam.name} on ${dateLabel(exam.date)}: facts come back more often before it.` : ""}
      </p>
      {newCount > 0 && (
        <p className="tiny muted">
          {newCount === count
            ? newCount === 1
              ? "It is learning now."
              : `All ${newCount} are learning now.`
            : newCount === 1
              ? "The new one is learning now."
              : `The ${newCount} new ones are learning now.`}{" "}
          A fact counts as recalled when you remember it on a later day.
        </p>
      )}
      <div className="fact-btns">
        <Link to="/review" className="btn">
          Done
        </Link>
        {conceptsDue && (
          <Link to={`/review/now/${courseId}`} className={left > 0 ? "btn" : "btn primary"}>
            Review concepts
          </Link>
        )}
        {left > 0 && (
          <button type="button" className="btn primary" onClick={onAnother}>
            Another round · {left} left today
          </button>
        )}
      </div>
    </div>
  );
}

export function FactsRoundPage() {
  const { courseId = "" } = useParams();
  const qc = useQueryClient();
  const q = useRound(courseId);
  const courses = useCourses();
  const title = courseTitles(courses.data)[courseId] ?? "Course";
  const [queue, setQueue] = useState<Turn[] | null>(null);
  const [at, setAt] = useState(0);
  const [tally, setTally] = useState<Tally>({ first: 0, later: 0, shown: 0 });
  const [nextDays, setNextDays] = useState<string[]>([]);
  const firstTry = useRef(new Map<string, "typed" | "shown">());
  const started = useRef(Date.now());
  const [confirmEnd, setConfirmEnd] = useState(false);
  const [loadingNext, setLoadingNext] = useState(false);
  useEffect(() => {
    if (q.data && queue === null && !loadingNext) setQueue(q.data.items.map((item) => ({ item, again: false })));
  }, [q.data, queue, loadingNext]);
  // Another round (2026-11-30): when more are left for today than one round holds (a higher number a day, or no
  // limit), the next round starts right away from a fresh pick.
  const another = async () => {
    setLoadingNext(true);
    const next = await q.refetch();
    firstTry.current.clear();
    started.current = Date.now();
    setTally({ first: 0, later: 0, shown: 0 });
    setNextDays([]);
    setAt(0);
    setQueue((next.data?.items ?? []).map((item) => ({ item, again: false })));
    setLoadingNext(false);
  };
  const refresh = () => {
    // not this round: a refetch would be empty now and replace the summary (gcTime 0 drops it on leaving)
    void qc.invalidateQueries({ queryKey: factKeys.all, predicate: (x) => x.queryKey[1] !== "round" });
    void qc.invalidateQueries({ queryKey: keys.history });
  };
  const total = q.data?.items.length ?? 0;
  const newTotal = q.data?.items.filter((i) => i.new).length ?? 0;
  const turn = queue?.[at];
  const finished = queue !== null && turn === undefined;
  useEffect(() => {
    if (finished) refresh(); // Review, the course and the exam show the new counts
  }, [finished]); // eslint-disable-line react-hooks/exhaustive-deps
  const done = tally.first + tally.later + tally.shown;
  const onDone = (o: FactOutcome, passed: boolean) => {
    const id = o.fact_id;
    if (!firstTry.current.has(id)) firstTry.current.set(id, o.mode);
    if (o.counted && o.next_due_on) setNextDays((d) => [...d, o.next_due_on!]);
    if (passed) {
      const first = firstTry.current.get(id);
      const again = queue!.slice(0, at).some((t) => t.item.fact_id === id);
      setTally((t) =>
        first === "shown" ? { ...t, shown: t.shown + 1 } : again ? { ...t, later: t.later + 1 } : { ...t, first: t.first + 1 },
      );
    } else {
      setQueue((list) => [...list!, { item: queue![at]!.item, again: true }]);
    }
    setAt((n) => n + 1);
  };
  const newNo = turn ? queue!.slice(0, at + 1).filter((t) => t.item.new && !t.again).length : 0;
  return (
    <div className="page fact-page">
      <Async q={q} lines={4} head={<PageHead title={`${title}: facts`} />}>
        {(round) =>
          round.items.length === 0 ? (
            <>
              <PageHead title={`${title}: facts`} crumbs={[{ to: "/review", label: "Review" }]} />
              <Empty title="Nothing to learn here today.">
                The next facts come back on their own day. <Link to={`/courses/${courseId}?tab=facts`}>See all facts</Link>
              </Empty>
            </>
          ) : (
            <>
              <div className="review-run-top">
                {turn ? (
                  <button type="button" className="linklike muted small" onClick={() => setConfirmEnd(true)}>
                    <span aria-hidden="true">✕</span> End round
                  </button>
                ) : (
                  <Link to="/review" className="muted small">
                    <span aria-hidden="true">✕</span> Back to Review
                  </Link>
                )}
                <span className="muted small">{title} · facts</span>
              </div>
              {turn && queue ? (
                <>
                  <Progress at={new Set(queue.slice(0, at + 1).map((t) => t.item.fact_id)).size} done={done} total={total} extra={newTotal ? plural(newTotal, "new", "new") : undefined} />
                  <FactTurn key={at} turn={turn} newNo={newNo} newTotal={newTotal} onDone={onDone} />
                </>
              ) : (
                queue && (
                  <RoundDone
                    courseId={courseId}
                    title={title}
                    count={total}
                    started={started.current}
                    tally={tally}
                    nextDays={nextDays}
                    summary={round.summary}
                    newCount={newTotal}
                    onAnother={() => void another()}
                  />
                )
              )}
              <Confirm
                open={confirmEnd}
                title="End this round?"
                confirmLabel="End round"
                onClose={() => setConfirmEnd(false)}
                onConfirm={() => {
                  setConfirmEnd(false);
                  setAt(queue?.length ?? 0);
                }}
              >
                What you answered is saved. The facts you did not get to stay for later.
              </Confirm>
            </>
          )
        }
      </Async>
    </div>
  );
}

// ---------------------------------------------------------------- the course's Facts tab

const STATUS_WORD: Record<Fact["status"], string> = { new: "New", learning: "Learning", due: "Due", recalled: "Recalled" };

function meta(f: Fact): string {
  if (f.status === "new") return "New";
  if (f.status === "due") return f.due_reason === "relearn" || f.due_reason === "exam_cap" ? "Due today, before the exam" : "Due today";
  const next = f.due_on ? `next ${daysFromToday(f.due_on) === 1 ? "tomorrow" : shortDay(f.due_on)}` : "";
  return [STATUS_WORD[f.status], next].filter(Boolean).join(" · ");
}

function Stats({ s }: { s: FactsSummary }) {
  return (
    <div className="fact-stats">
      <span>
        <b>{s.total}</b>
        {s.total === 1 ? "fact" : "facts"}
      </span>
      <span>
        <b>{s.recalled}</b>recalled
      </span>
      <span>
        <b>{s.learning}</b>learning
      </span>
      <span>
        <b>{s.new}</b>new
      </span>
    </div>
  );
}

function PaceLine({ s, courseTitle }: { s: FactsSummary; courseTitle: string }) {
  const p = s.pace;
  const exam = p.exam;
  const [changing, setChanging] = useState(false);
  return (
    <>
    <p className="tiny muted">
      {p.per_day === null ? (
        "All new facts at once."
      ) : (
        <>
          Up to {p.per_day} new a day
          {p.boost_until ? ` until ${dateLabel(p.boost_until)}, then ${p.base_per_day}` : ""}.
        </>
      )}{" "}
      <button type="button" className="linklike" onClick={() => setChanging(true)}>
        Change
      </button>
      {exam && p.enough && s.new > 0 && p.per_day !== null ? ` Each new fact comes up on at least 3 separate days before ${exam.name} on ${dateLabel(exam.date)}.` : ""}
      {exam && !p.enough ? (
        <>
          {" "}
          Not every new fact comes up on 3 separate days before {exam.name}. <Link to={`/exams/${exam.target_id}`}>See the exam</Link>
        </>
      ) : null}
    </p>
    {changing && <PaceDialog s={s} courseTitle={courseTitle} onClose={() => setChanging(false)} />}
    </>
  );
}

const DEFAULT_PER_DAY = 15;
const MAX_PER_DAY = 200;
const ROUND_SIZE = 30;
const SECONDS_PER_FACT = 12; // as the server's estimate on Review

/**
 * New facts a day for one course (2026-11-30): a number (1–200) or no limit. Facts already started come back on
 * their own days either way; an accepted exam boost stays.
 */
function PaceDialog({ s, courseTitle, onClose }: { s: FactsSummary; courseTitle: string; onClose: () => void }) {
  const qc = useQueryClient();
  const base = s.pace.base_per_day;
  const [noLimit, setNoLimit] = useState(base === null);
  const [text, setText] = useState(String(base ?? DEFAULT_PER_DAY));
  const n = Number(text);
  const valid = noLimit || (Number.isInteger(n) && n >= 1 && n <= MAX_PER_DAY);
  const save = useMutation({
    mutationFn: () =>
      request<FactsSummary>(`/courses/${s.course_id}/facts/pace`, { method: "POST", json: noLimit ? { no_limit: true } : { per_day: n } }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: factKeys.all });
      void qc.invalidateQueries({ queryKey: keys.history });
      onClose();
    },
  });
  const today = noLimit ? s.new : valid ? Math.min(n, s.new) : 0;
  function submit(e: FormEvent) {
    e.preventDefault();
    if (valid) save.mutate();
  }
  return (
    <Modal open title="New facts a day" onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p className="small muted" style={{ margin: 0 }}>
          For {courseTitle}. Facts you already started come back on their own days either way.
        </p>
        <fieldset className="pace-options">
          <legend className="sr-only">New facts a day</legend>
          <label className={`pace-option${noLimit ? "" : " on"}`}>
            <input type="radio" name="pace" checked={!noLimit} onChange={() => setNoLimit(false)} />
            <span>
              <b>
                Up to{" "}
                <input
                  type="number"
                  className="pace-number"
                  aria-label="New facts a day"
                  inputMode="numeric"
                  value={text}
                  onFocus={() => setNoLimit(false)}
                  onChange={(e) => {
                    setText(e.target.value);
                    setNoLimit(false);
                  }}
                />{" "}
                a day
              </b>
              <span className="tiny muted">
                1 to {MAX_PER_DAY}. {DEFAULT_PER_DAY} is the default: a few minutes for the new ones, and the reviews they
                bring stay small.
              </span>
            </span>
          </label>
          <label className={`pace-option${noLimit ? " on" : ""}`}>
            <input type="radio" name="pace" checked={noLimit} onChange={() => setNoLimit(true)} />
            <span>
              <b>No limit</b>
              <span className="tiny muted">
                {s.new > 0 ? `All ${plural(s.new, "new fact")} can come today.` : "Every new fact can come the day it is added."} They
                all come back on the next days too.
              </span>
            </span>
          </label>
        </fieldset>
        {!valid && <p className="small warnline">Enter a number from 1 to {MAX_PER_DAY}.</p>}
        {valid && today > ROUND_SIZE && (
          <p className="notice warn small" style={{ margin: 0 }}>
            At {today} new today, expect most of them to come back tomorrow and the day after as well: about{" "}
            {Math.max(1, Math.round((today * SECONDS_PER_FACT) / 60))} minutes a day for those alone.
          </p>
        )}
        {s.pace.boost_until && !noLimit && (
          <p className="tiny muted" style={{ margin: 0 }}>
            The {s.pace.per_day} a day you accepted until {dateLabel(s.pace.boost_until)} stays; after it, this number.
          </p>
        )}
        {save.error && <ErrorNote error={save.error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={!valid || save.isPending}>
            Save
          </button>
        </div>
      </form>
    </Modal>
  );
}

function linesOf(text: string): string[] {
  return [...new Set(text.split("\n").map((l) => l.trim()).filter(Boolean))];
}

/** + Add a fact: question, answer, other accepted answers, the other way round, a concept. Nothing else. */
function AddFact({ courseId, concepts, open, onClose }: { courseId: string; concepts: ConceptRow[]; open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const [prompt, setPrompt] = useState("");
  const [answer, setAnswer] = useState("");
  const [accepted, setAccepted] = useState("");
  const [both, setBoth] = useState(false);
  const [backPrompt, setBackPrompt] = useState("");
  const [backAnswer, setBackAnswer] = useState("");
  const [concept, setConcept] = useState("");
  const [skipped, setSkipped] = useState(false);
  const reset = () => {
    setPrompt("");
    setAnswer("");
    setAccepted("");
    setBoth(false);
    setBackPrompt("");
    setBackAnswer("");
    setSkipped(false);
  };
  const add = useMutation({
    mutationFn: () =>
      request<{ created: Fact[]; skipped: string[] }>(`/courses/${courseId}/facts`, {
        method: "POST",
        json: {
          facts: [
            {
              prompt,
              answer,
              accepted: linesOf(accepted),
              concept_id: concept || null,
              reverse: both ? { prompt: backPrompt, answer: backAnswer, accepted: [] } : null,
            },
          ],
        },
      }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: factKeys.all });
      if (r.created.length === 0) {
        setSkipped(true);
        return;
      }
      reset();
      onClose();
    },
  });
  const ready = prompt.trim() && answer.trim() && (!both || (backPrompt.trim() && backAnswer.trim()));
  return (
    <Modal open={open} title="Add a fact" onClose={onClose}>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready) add.mutate();
        }}
      >
        <label className="field">
          Question
          <input type="text" value={prompt} maxLength={500} required onChange={(e) => setPrompt(e.target.value)} placeholder="Which port does Kerberos use?" autoFocus />
        </label>
        <label className="field">
          Answer
          <input type="text" value={answer} maxLength={200} required onChange={(e) => setAnswer(e.target.value)} />
        </label>
        <label className="field">
          Also accept (optional, one per line)
          <textarea rows={2} value={accepted} onChange={(e) => setAccepted(e.target.value)} placeholder="e.g. a short form" />
        </label>
        <label className="row small" style={{ gap: 8 }}>
          <input type="checkbox" checked={both} onChange={(e) => setBoth(e.target.checked)} />
          Also the other way round
        </label>
        {both && (
          <div className="stack fact-back">
            <label className="field">
              Other way round: question
              <input type="text" value={backPrompt} maxLength={500} onChange={(e) => setBackPrompt(e.target.value)} placeholder="Which service uses port 88?" />
            </label>
            <label className="field">
              Other way round: answer
              <input type="text" value={backAnswer} maxLength={200} onChange={(e) => setBackAnswer(e.target.value)} />
            </label>
            <p className="tiny muted">The two never come up on the same day.</p>
          </div>
        )}
        {concepts.length > 0 && (
          <label className="field">
            Concept (optional)
            <select value={concept} onChange={(e) => setConcept(e.target.value)}>
              <option value="">None</option>
              {concepts.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.term}
                </option>
              ))}
            </select>
          </label>
        )}
        {skipped && <p className="notice small">This course already has that question.</p>}
        {add.error && <ErrorNote error={add.error} />}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={!ready || add.isPending}>
            Add
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Change a fact's answers or remove it (restorable for 30 days). Its schedule stays. */
function EditFact({ fact, onClose, onRemoved }: { fact: Fact; onClose: () => void; onRemoved: (f: Fact) => void }) {
  const qc = useQueryClient();
  const [prompt, setPrompt] = useState(fact.prompt);
  const [answer, setAnswer] = useState(fact.answer);
  const [accepted, setAccepted] = useState(fact.accepted.join("\n"));
  const [group, setGroup] = useState(fact.group ?? "");
  const [confirm, setConfirm] = useState(false);
  const save = useMutation({
    mutationFn: () =>
      request<Fact>(`/facts/${fact.id}`, {
        method: "PATCH",
        json: { prompt, answer, accepted: linesOf(accepted), group: group.trim() || null },
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: factKeys.all });
      onClose();
    },
  });
  const remove = useMutation({
    mutationFn: () => request<Fact>(`/facts/${fact.id}`, { method: "DELETE" }),
    onSuccess: (f) => {
      void qc.invalidateQueries({ queryKey: factKeys.all });
      void qc.invalidateQueries({ queryKey: ["deleted"] });
      setConfirm(false);
      onRemoved(f);
    },
  });
  return (
    <>
      <Modal open title="Change a fact" onClose={onClose}>
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            if (prompt.trim() && answer.trim()) save.mutate();
          }}
        >
          <label className="field">
            Question
            <input type="text" value={prompt} maxLength={500} required onChange={(e) => setPrompt(e.target.value)} />
          </label>
          <label className="field">
            Answer
            <input type="text" value={answer} maxLength={200} required onChange={(e) => setAnswer(e.target.value)} />
          </label>
          <label className="field">
            Also accept (one per line)
            <textarea rows={2} value={accepted} onChange={(e) => setAccepted(e.target.value)} />
          </label>
          <label className="field">
            Group (optional)
            <input type="text" value={group} maxLength={80} onChange={(e) => setGroup(e.target.value)} />
          </label>
          {fact.sources.length > 0 && <p className="tiny muted">From {fact.sources.join(" · ")}</p>}
          <p className="tiny muted">Changing it keeps when it comes back.</p>
          {save.error && <ErrorNote error={save.error} />}
          <div className="row" style={{ justifyContent: "space-between" }}>
            <button type="button" className="btn danger" onClick={() => setConfirm(true)}>
              Remove
            </button>
            <span className="row">
              <button type="button" className="btn" onClick={onClose}>
                Cancel
              </button>
              <button type="submit" className="btn primary" disabled={save.isPending}>
                Save
              </button>
            </span>
          </div>
        </form>
      </Modal>
      <Confirm
        open={confirm}
        title="Remove this fact?"
        confirmLabel="Remove"
        danger
        busy={remove.isPending}
        onClose={() => setConfirm(false)}
        onConfirm={() => remove.mutate()}
      >
        “{fact.prompt}” no longer comes up. Its answers stay, and you can restore it for 30 days (here, or in Settings ›
        Data &amp; backups › Recently deleted).
        {remove.error && <ErrorNote error={remove.error} />}
      </Confirm>
    </>
  );
}

function groupsOf(items: Fact[]): [string, Fact[]][] {
  const out = new Map<string, Fact[]>();
  for (const f of items) {
    const g = f.group ?? "";
    out.set(g, [...(out.get(g) ?? []), f]);
  }
  // facts without a group last
  return [...out.entries()].sort(([a], [b]) => Number(a === "") - Number(b === ""));
}

export function CourseFactsTab({ courseId, concepts }: { courseId: string; concepts: ConceptRow[] }) {
  const qc = useQueryClient();
  const q = useCourseFacts(courseId);
  const courses = useCourses();
  const courseTitle = courseTitles(courses.data)[courseId] ?? "this course";
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<Fact | null>(null);
  const [removed, setRemoved] = useState<Fact | null>(null);
  const restore = useMutation({
    mutationFn: (id: string) => request<Fact>(`/facts/${id}/restore`, { method: "POST" }),
    onSuccess: () => {
      setRemoved(null);
      void qc.invalidateQueries({ queryKey: factKeys.all });
      void qc.invalidateQueries({ queryKey: ["deleted"] });
    },
  });
  return (
    <section className="course-facts" aria-label="Facts">
      <Async q={q} lines={4}>
        {(data: CourseFacts) => {
          const s = data.summary;
          const today = s.due + s.new_today;
          return (
            <>
              <div className="course-facts-head">
                <div>
                  {s.total > 0 && <Stats s={s} />}
                  {s.total > 0 && <PaceLine s={s} courseTitle={courseTitle} />}
                </div>
                <div className="row">
                  <button type="button" className="btn" onClick={() => setAdding(true)}>
                    + Add a fact
                  </button>
                  <Link to={`/library/import?anki=1&course=${courseId}`} className="btn ghost">
                    Import from Anki
                  </Link>
                  {today > 0 && (
                    <Link to={`/review/facts/${courseId}`} className="btn primary">
                      Learn facts
                    </Link>
                  )}
                </div>
              </div>
              {removed && (
                <div className="notice small row" role="status">
                  <span>Removed “{removed.prompt}”.</span>
                  <button type="button" className="btn small" disabled={restore.isPending} onClick={() => restore.mutate(removed.id)}>
                    Restore
                  </button>
                  {restore.error && <ErrorNote error={restore.error} />}
                </div>
              )}
              {data.items.length === 0 ? (
                <Empty title="No facts yet.">
                  Facts are things to learn by heart: ports, abbreviations, dates, terms. Ask your assistant to make them from
                  your material (for example “make facts for the ports on pages 14–16”), or add one yourself.
                </Empty>
              ) : (
                <div className="card fact-list">
                  {groupsOf(data.items).map(([group, list]) => (
                    <div key={group || "none"}>
                      {(group || data.items.some((f) => f.group)) && (
                        <div className="fact-group">
                          <span>{group || "Other"}</span>
                          <span>{list.length}</span>
                        </div>
                      )}
                      <ul className="list">
                        {list.map((f) => (
                          <li key={f.id}>
                            <button type="button" className="fact-row" onClick={() => setEditing(f)}>
                              <span className="fact-row-qa">
                                {f.prompt} <b>{f.answer}</b>
                                {f.pair_id && data.items.some((o) => o.id === f.pair_id) && <span className="fact-both">both ways</span>}
                                <span className="fact-row-meta">{meta(f)}</span>
                              </span>
                              <span className={`fact-status ${f.status}`}>{STATUS_WORD[f.status]}</span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </div>
              )}
              <p className="tiny muted">
                Your assistant makes facts from your material when you ask, each with its page. Facts never count toward a
                concept’s grade. Tap a fact to change or remove it.
              </p>
            </>
          );
        }}
      </Async>
      <AddFact courseId={courseId} concepts={concepts} open={adding} onClose={() => setAdding(false)} />
      {editing && (
        <EditFact
          key={editing.id}
          fact={editing}
          onClose={() => setEditing(null)}
          onRemoved={(f) => {
            setEditing(null);
            setRemoved(f);
          }}
        />
      )}
    </section>
  );
}

// ---------------------------------------------------------------- the exam's Facts card

const KEEP_STORE = "rs-facts-keep-pace";

function keptPace(targetId: string): boolean {
  try {
    return localStorage.getItem(`${KEEP_STORE}-${targetId}`) === "1";
  } catch {
    return false;
  }
}

/**
 * On the exam's readiness page: the course's facts on their own line, and the offer of more new facts a day when the
 * pace is too slow for this exam. Nothing changes unless the learner accepts.
 */
export function FactsExamCard({ courseId, targetId }: { courseId: string; targetId: string }) {
  const qc = useQueryClient();
  const q = useCourseFacts(courseId);
  const [kept, setKept] = useState(() => keptPace(targetId));
  const pace = useMutation({
    mutationFn: (json: { boost_per_day: number | null; boost_until: string | null }) =>
      request<FactsSummary>(`/courses/${courseId}/facts/pace`, { method: "POST", json }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: factKeys.all }),
  });
  const s = q.data?.summary;
  const words = useMemo(() => (s ? `${s.recalled} of ${s.total} recalled · ${s.learning} learning · ${s.new} new` : ""), [s]);
  if (!s || s.total === 0) return null;
  const p = s.pace;
  const forThis = p.exam?.target_id === targetId;
  const keep = () => {
    setKept(true);
    try {
      localStorage.setItem(`${KEEP_STORE}-${targetId}`, "1");
    } catch {
      /* only a convenience */
    }
  };
  return (
    <Card title="Facts" meta="Learned by heart, apart from concepts">
      <div className="stack">
        <p className="small" style={{ margin: 0 }}>
          <b>{words}</b>
          {s.due + s.new_today > 0 && (
            <>
              {" "}
              · <Link to={`/review/facts/${courseId}`}>Learn facts</Link>
            </>
          )}
        </p>
        {forThis && !p.enough && p.suggested && !kept && (
          <>
            <p className="warnline small">
              At {p.per_day} new a day, not every new fact comes up on at least 3 separate days before {dateLabel(p.exam!.date)}.{" "}
              <b>Learn {p.suggested} new a day</b> until then?
            </p>
            <div className="row">
              <button type="button" className="btn" onClick={keep}>
                Keep {p.per_day}
              </button>
              <button
                type="button"
                className="btn primary"
                disabled={pace.isPending}
                onClick={() => pace.mutate({ boost_per_day: p.suggested, boost_until: p.exam!.date })}
              >
                {p.suggested} a day until {dateLabel(p.exam!.date)}
              </button>
            </div>
          </>
        )}
        {forThis && !p.enough && !p.suggested && s.new > 0 && (
          <p className="small muted">The exam is too close for every new fact to come up on 3 days before it; the ones you learn still help.</p>
        )}
        {p.boost_until && (
          <p className="small">
            {p.per_day} new a day until {dateLabel(p.boost_until)}, then {p.base_per_day}.{" "}
            <button
              type="button"
              className="linklike"
              disabled={pace.isPending}
              onClick={() => pace.mutate({ boost_per_day: null, boost_until: null })}
            >
              Back to {p.base_per_day} a day
            </button>
          </p>
        )}
        {pace.error && <ErrorNote error={pace.error} />}
        <p className="tiny muted" style={{ margin: 0 }}>
          Facts never count toward a concept’s grade: a right answer is not understanding.
        </p>
      </div>
    </Card>
  );
}
