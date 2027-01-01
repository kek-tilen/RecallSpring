import { ANSWER_FOLDER, AnswerPhotos, SavedPhotos, usePhotos } from "../components/Photos";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { AnswerClock, watchActivity } from "../answerClock";
import { Link, useLocation, useParams, useSearchParams } from "react-router";
import { get, newKey, request } from "../api";
import { SelfAssessOffer, SelfCheckNote, SelfTag } from "../components/SelfAssess";
import { Async, Card, ErrorNote, GradeChip, PageHead, Sheet } from "../components/ui";
import { UNSURE_HINT, dateTime } from "../format";
import { keys } from "../queries";
import { useOnline, usePhone } from "../media";
import type { AttemptDetail, ConceptRow, ReviewRunView } from "../types";
import { QuestionText } from "../components/QuestionText";
import { CodeHint, CodeToggle, useCodeAnswer } from "../components/CodeAnswer";

/**
 * Pages an assistant links to when it cannot show RecallSpring's forms inside its chat (e.g. Codex): answer one
 * question, or summarise what was just taught. The text is saved exactly as typed, before any assistant sees it.
 * A draft stays in this browser until it is saved, so closing the tab loses nothing.
 *
 * The same forms appear inside RecallSpring's Chat when ChatGPT asks for them (ChatAnswerForm, ChatSummaryForm):
 * there, saving also tells ChatGPT (onSaved), so the learner does not have to.
 */

interface QuestionView {
  id: string;
  course_id: string;
  bloom_level: number;
  prompt: string;
  rubric: Record<string, unknown> | null;
  latest_attempt_id?: string | null;
}

interface Draft {
  text: string;
  key: string; // client_request_id: the same one on every retry, so a lost response never saves twice
  at?: number; // when it was last typed (ms); older than DRAFT_DAYS and it is dropped
}

/** A draft that is never saved is kept this long in this browser (2026-11-29). */
export const DRAFT_DAYS = 7;
const DRAFT_PREFIXES = ["rs-answer-draft:", "rs-answer-note:", "rs-summary-draft:"];

function stale(d: Partial<Draft>, now: number): boolean {
  return typeof d.at === "number" && now - d.at > DRAFT_DAYS * 86_400_000;
}

function readDraft(storeKey: string, initial = ""): Draft {
  try {
    const raw = localStorage.getItem(storeKey);
    if (raw) {
      const d = JSON.parse(raw) as Partial<Draft>;
      if (stale(d, Date.now())) localStorage.removeItem(storeKey);
      else if (typeof d.text === "string" && typeof d.key === "string") return { text: d.text, key: d.key, at: d.at };
    }
  } catch {
    /* storage unavailable: start empty */
  }
  return { text: initial, key: newKey() };
}

/** Drops drafts older than DRAFT_DAYS from this browser; run once when the app starts. */
export function dropOldDrafts(now = Date.now()) {
  try {
    const old: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (!k || !DRAFT_PREFIXES.some((p) => k.startsWith(p))) continue;
      try {
        if (stale(JSON.parse(localStorage.getItem(k) ?? "{}") as Partial<Draft>, now)) old.push(k);
      } catch {
        /* not ours to judge */
      }
    }
    old.forEach((k) => localStorage.removeItem(k));
  } catch {
    /* storage unavailable */
  }
}

/** ``initial`` is the text when nothing is stored yet (Change answer starts from the saved answer). */
export function useDraft(storeKey: string, initial = ""): [Draft, (text: string) => void, () => void] {
  const [draft, setDraft] = useState<Draft>(() => readDraft(storeKey, initial));
  // eslint-disable-next-line react-hooks/exhaustive-deps -- the initial text matters only for a new key
  useEffect(() => setDraft(readDraft(storeKey, initial)), [storeKey]);
  const update = (text: string) => {
    const next = { ...draft, text, at: Date.now() };
    setDraft(next);
    try {
      localStorage.setItem(storeKey, JSON.stringify(next));
    } catch {
      /* storage full or blocked: the text is still on screen */
    }
  };
  const clear = () => {
    try {
      localStorage.removeItem(storeKey);
    } catch {
      /* ignore */
    }
  };
  return [draft, update, clear];
}

export function BackToAssistant({ what }: { what: string }) {
  return (
    <div className="notice stack" role="status">
      <strong>{what}</strong>
      <span className="small">Go back to your assistant and tell it you are done. It reads your text from RecallSpring.</span>
    </div>
  );
}

// ---------------------------------------------------------------- the save key (2026-11-28)

const MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
/** Ctrl + Enter (⌘ + Enter on a Mac) saves from inside the answer. */
export const SAVE_KEY = MAC ? "⌘ + Enter" : "Ctrl + Enter";
export const SAVE_KEY_ARIA = MAC ? "Meta+Enter" : "Control+Enter";
const SAVE_KEY_USES = "rs-save-key-uses";
/** The quiet hint in the answer box goes away once the key has been used this many times. */
const HINT_UNTIL = 3;

function saveKeyUses(): number {
  try {
    return Number(localStorage.getItem(SAVE_KEY_USES)) || 0;
  } catch {
    return 0;
  }
}

/** True when the key was Ctrl/⌘ + Enter (and counted); the caller then saves. */
export function isSaveKey(e: KeyboardEvent): boolean {
  if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return false;
  e.preventDefault();
  try {
    localStorage.setItem(SAVE_KEY_USES, String(saveKeyUses() + 1));
  } catch {
    /* storage blocked: the hint simply stays */
  }
  return true;
}

/**
 * The hint, said indirectly (2026-11-28): on the Save button's tooltip always, and as a faint line in the corner of
 * the answer box only while you type, until you have used the key a few times.
 */
export function useSaveKeyHint(hasText: boolean) {
  const [focused, setFocused] = useState(false);
  const [uses] = useState(saveKeyUses);
  return {
    boxProps: { onFocus: () => setFocused(true), onBlur: () => setFocused(false) },
    hint:
      focused && hasText && uses < HINT_UNTIL ? (
        <span className="save-key-hint" aria-hidden="true">
          {SAVE_KEY} to save
        </span>
      ) : null,
  };
}

// ---------------------------------------------------------------- one question

interface Saved {
  attempt_id: string;
  saved_at: string;
}

export function AnswerPage() {
  const { questionId = "" } = useParams();
  const [params] = useSearchParams();
  const question = useQuery({ queryKey: ["questions", questionId], queryFn: () => get<QuestionView>(`/questions/${questionId}`) });
  return (
    <div className="page">
      <PageHead title="Answer a question" sub="Type your answer in your own words. It is saved exactly as you write it, before your assistant grades it." />
      <Async q={question}>{(q) => <AnswerForm key={q.id} q={q} sessionId={params.get("session")} />}</Async>
    </div>
  );
}

/** In Chat: the answer form ChatGPT asked for. ``onSaved`` runs after the answer is saved (then ChatGPT is told). */
export function ChatAnswerForm({
  questionId,
  onSaved,
}: {
  questionId: string;
  onSaved: (kind: AnswerKind, photoIds: string[], unsure: boolean) => void;
}) {
  const question = useQuery({ queryKey: ["questions", questionId], queryFn: () => get<QuestionView>(`/questions/${questionId}`) });
  return <Async q={question}>{(q) => <AnswerForm key={q.id} q={q} sessionId={null} onSaved={onSaved} />}</Async>;
}

export type AnswerKind = "answer" | "dont_know";

/**
 * In Chat, the answer form of an earlier turn: the question with the learner's newest answer to it (and its grade
 * once there is one), so the conversation still shows what was sent. Not answered yet: a link to the form.
 */
export function ChatSentAnswer({ questionId }: { questionId: string }) {
  const question = useQuery({ queryKey: ["questions", questionId], queryFn: () => get<QuestionView>(`/questions/${questionId}`) });
  const attemptId = question.data?.latest_attempt_id ?? null;
  const attempt = useQuery({
    queryKey: ["attempt", attemptId],
    queryFn: () => get<AttemptDetail>(`/attempts/${attemptId}`),
    enabled: !!attemptId,
  });
  return (
    <Async q={question} lines={2}>
      {(q) => {
        if (!q.latest_attempt_id) {
          return (
            <p className="tiny muted" style={{ margin: 0 }}>
              <Link to={`/answer/${q.id}`}>Answer form</Link> (not answered yet)
            </p>
          );
        }
        const a = attempt.data;
        const current = a ? (a.assessments.find((s) => s.id === a.effective_assessment_id) ?? a.assessments.at(-1)) : undefined;
        return (
          <div className="stack chat-form-saved" style={{ gap: 8 }}>
            <p className="tiny muted" style={{ margin: 0 }}>
              Question · Bloom {q.bloom_level}
            </p>
            <QuestionText text={q.prompt} style={{ margin: 0, fontWeight: 600 }} />
            {attempt.error && <ErrorNote error={attempt.error} />}
            {a && (
              <>
                {a.kind === "answer" ? (
                  <div className="chat-form-answer pre" aria-label="Your answer">
                    {a.answer_text || "(photos only)"}
                  </div>
                ) : (
                  <p className="small muted" style={{ margin: 0 }}>
                    You said you don&apos;t know.
                  </p>
                )}
                <SavedPhotos ids={a.photos ?? []} label="Photos saved with your answer" />
                <div className="row tiny muted" style={{ gap: 8, flexWrap: "wrap" }}>
                  {a.kind === "answer" && a.unsure && <span className="chip">Unsure</span>}
                  {current && <GradeChip grade={current.grade} status={current.status} />}
                  <SelfTag a={current} />
                  <span>
                    Saved {dateTime(a.submitted_at)}
                    {!current && " · not graded yet"} · <Link to={`/courses/${q.course_id}?tab=answers`}>All answers</Link>
                  </span>
                </div>
                <SelfCheckNote attempt={a} />
                {!current && a.kind === "answer" && (
                  <SelfAssessOffer attemptId={a.id} intro="ChatGPT not available? Check your answer against the expected points." />
                )}
              </>
            )}
          </div>
        );
      }}
    </Async>
  );
}

/**
 * ADR-014 §3: how long this question is open and visible, without pauses over 5 minutes (time spent, never
 * learning). Kept in this browser with the draft, so a reload does not lose it; cleared once the answer is saved.
 */
function useAnswerClock(questionId: string): { clock: AnswerClock; saved: () => void } {
  const storeKey = `rs-answer-time:${questionId}`;
  const done = useRef(false);
  const [clock] = useState(() => {
    let start: number | null = null;
    try {
      start = Number(localStorage.getItem(storeKey)) || null;
    } catch {
      /* storage unavailable: start at zero */
    }
    return new AnswerClock({ [questionId]: start }, Date.now(), questionId);
  });
  useEffect(() => {
    const keep = () => {
      const seconds = clock.seconds(questionId);
      if (done.current || seconds === null) return;
      try {
        localStorage.setItem(storeKey, String(seconds));
      } catch {
        /* storage full or blocked: the time on screen still counts */
      }
    };
    const stop = watchActivity(clock, document);
    document.addEventListener("visibilitychange", keep);
    window.addEventListener("pagehide", keep);
    return () => {
      keep();
      stop();
      document.removeEventListener("visibilitychange", keep);
      window.removeEventListener("pagehide", keep);
    };
  }, [clock, questionId, storeKey]);
  const saved = () => {
    done.current = true;
    try {
      localStorage.removeItem(storeKey);
    } catch {
      /* ignore */
    }
  };
  return { clock, saved };
}

/** Inside Review now: where the answer goes, and Change answer (the saved text and note to start from). */
export interface InReview {
  runId: string;
  position: number;
  change?: { text: string; note: string | null; unsure: boolean };
  onSaved: (run: ReviewRunView, kind: AnswerKind) => void;
  onCancel?: () => void;
  /** Skip for now (phones, 2026-11-29): on to the next question, this one stays open. */
  onSkip?: () => void;
  /** The save button's words (the warm-up says "Save and check"). */
  saveLabel?: string;
}

/** Review now (2026-11-27, kept runs 2026-11-28): the answer form inside a review; after saving, the review moves on. */
export function ReviewAnswer({
  courseId,
  item,
  review,
}: {
  courseId: string;
  item: { question_id: string; bloom_level: number; prompt: string };
  review: InReview;
}) {
  const q: QuestionView = { id: item.question_id, course_id: courseId, bloom_level: item.bloom_level, prompt: item.prompt, rubric: null };
  return <AnswerForm key={`${q.id}:${review.change ? "change" : "new"}`} q={q} sessionId={null} inReview={review} />;
}

function AnswerForm({ q, sessionId, onSaved, inReview }: {
  q: QuestionView;
  sessionId: string | null;
  onSaved?: (kind: AnswerKind, photoIds: string[], unsure: boolean) => void;
  inReview?: InReview;
}) {
  const qc = useQueryClient();
  const changing = inReview?.change;
  const [draft, setText, clearDraft] = useDraft(`rs-answer-draft:${q.id}${changing ? ":change" : ""}`, changing?.text ?? "");
  const codeBox = useCodeAnswer(q.prompt, setText);
  // A note for the assistant (Review now, 2026-11-28): read when it grades, never graded.
  const [note, setNote, clearNote] = useDraft(`rs-answer-note:${q.id}${changing ? ":change" : ""}`, changing?.note ?? "");
  const [noteOpen, setNoteOpen] = useState(false);
  // "I don't know" is another request than the answer, so it needs its own key (the server takes only a UUID)
  const dontKnowKey = useRef(newKey());
  const [openNotes, setOpenNotes] = useState(false);
  // 2026-11-26: "I don't know" while the box is empty; once there is an answer, "Unsure" marks it instead.
  const [unsure, setUnsure] = useState(changing?.unsure ?? false);
  // 2026-11-27: on phones Unsure and I don't know are both always visible; with text, I don't know asks first.
  const phone = usePhone();
  // 2026-11-29: on phones the review's other choices sit behind More, so Save gets the whole width.
  const bar = !!inReview && phone;
  const [more, setMore] = useState(false);
  const unsureNow = useRef(false); // "Save, but I'm unsure" saves at once, before the state has changed
  // Offline (2026-11-29): the draft stays in this browser; saving waits for the connection.
  const online = useOnline();
  const [wasOffline, setWasOffline] = useState(false);
  useEffect(() => {
    if (!online) setWasOffline(true);
  }, [online]);
  const [dropAnswer, setDropAnswer] = useState(false);
  const [saved, setSaved] = useState<Saved | null>(null);
  const [savedPhotos, setSavedPhotos] = useState<string[]>([]);
  // In Chat the saved answer stays in the conversation, so the learner still sees what they sent.
  const [savedText, setSavedText] = useState<string | null>(null);
  const photos = usePhotos(q.course_id, ANSWER_FOLDER);
  const timing = useAnswerClock(q.id);
  const hasAnswer = !!draft.text.trim() || photos.ids.length > 0;
  const markedUnsure = hasAnswer && unsure;
  const keyHint = useSaveKeyHint(!!draft.text.trim());
  const fields = (kind: AnswerKind) => ({
    client_request_id: draft.key,
    kind,
    answer_text: kind === "answer" ? draft.text : "",
    answer_mode: openNotes ? "open_notes" : "closed_notes",
    photo_ids: kind === "answer" ? photos.ids : [],
    answer_seconds: timing.clock.seconds(q.id),
    unsure: kind === "answer" && hasAnswer && (unsure || unsureNow.current),
  });
  const save = useMutation({
    mutationFn: async (kind: AnswerKind): Promise<{ saved: Saved; run?: ReviewRunView }> => {
      if (inReview) {
        const run = await request<ReviewRunView>(`/reviews/runs/${inReview.runId}/items/${inReview.position}/answer`, {
          key: kind === "answer" ? draft.key : dontKnowKey.current,
          json: { ...fields(kind), learner_note: note.text.trim() || null, replace: !!changing },
        });
        const a = run.items[inReview.position]?.answer;
        return { saved: { attempt_id: a?.attempt_id ?? "", saved_at: a?.submitted_at ?? "" }, run };
      }
      const saved = await request<Saved>("/attempts", { key: draft.key, json: { question_id: q.id, session_id: sessionId || null, ...fields(kind) } });
      return { saved };
    },
    onSuccess: ({ saved: s, run }, kind) => {
      const sentPhotos = kind === "answer" ? photos.ids : [];
      timing.saved();
      clearDraft();
      clearNote();
      photos.clear();
      setSavedPhotos(sentPhotos);
      setSavedText(kind === "answer" ? draft.text : null);
      setSaved(s);
      void qc.invalidateQueries({ queryKey: keys.dashboard });
      void qc.invalidateQueries({ queryKey: ["questions", q.id] });
      void qc.invalidateQueries({ queryKey: keys.reviews });
      void qc.invalidateQueries({ queryKey: keys.reviewRuns });
      void qc.invalidateQueries({ queryKey: ["answers", "waiting"] });
      onSaved?.(kind, sentPhotos, kind === "answer" && markedUnsure);
      if (inReview && run) inReview.onSaved(run, kind);
    },
  });
  const saveKey = (e: KeyboardEvent<HTMLElement>) => {
    if (isSaveKey(e) && hasAnswer && online && !photos.saving && !save.isPending) save.mutate("answer");
  };
  const saveLabel = inReview ? (changing ? "Save the new answer" : (inReview.saveLabel ?? "Save and next")) : onSaved ? "Save and send to ChatGPT" : "Save answer";

  if (saved && inReview) return null;
  if (saved && onSaved) {
    return (
      <div className="stack chat-form-saved" style={{ gap: 8 }}>
        <p className="tiny muted" style={{ margin: 0 }}>
          Question · Bloom {q.bloom_level}
        </p>
        <QuestionText text={q.prompt} style={{ margin: 0, fontWeight: 600 }} />
        {savedText !== null ? (
          <div className="chat-form-answer pre" aria-label="Your answer">
            {savedText || "(photos only)"}
          </div>
        ) : (
          <p className="small muted" style={{ margin: 0 }}>
            You said you don&apos;t know.
          </p>
        )}
        <p className="notice small" role="status" style={{ margin: 0 }}>
          Your answer was saved at {dateTime(saved.saved_at)}
          {savedText !== null && markedUnsure ? ", marked as unsure," : ""} and ChatGPT was told.
        </p>
        <SavedPhotos ids={savedPhotos.map((id) => ({ id }))} label="Photos saved with your answer" />
      </div>
    );
  }
  if (saved) {
    return (
      <Card title="Saved">
        <div className="stack" style={{ gap: 12 }}>
          <BackToAssistant
            what={`Your answer was saved at ${dateTime(saved.saved_at)}${savedText !== null && markedUnsure ? ", marked as unsure" : ""}.`}
          />
          <SavedPhotos ids={savedPhotos.map((id) => ({ id }))} label="Photos saved with your answer" />
          <p className="small muted" style={{ margin: 0 }}>
            Your assistant gives feedback; you can see it later under the concept in <Link to={`/courses/${q.course_id}`}>the course</Link>.
          </p>
          {savedText !== null && <SelfAssessOffer attemptId={saved.attempt_id} />}
        </div>
      </Card>
    );
  }

  return (
    <Card title={`Question · Bloom ${q.bloom_level}`}>
      <form
        className="stack"
        style={{ gap: 12 }}
        onSubmit={(e) => {
          e.preventDefault();
          if (hasAnswer && online && !photos.saving) save.mutate("answer");
        }}
        onPaste={photos.onPaste}
        {...photos.dropProps}
      >
        <QuestionText id="answer-prompt" text={q.prompt} style={{ margin: 0, fontWeight: 600 }} />
        {q.rubric && !inReview && (
          <p className="notice small" style={{ margin: 0 }}>
            You already answered this question once. A new answer is saved as another attempt.
          </p>
        )}
        {changing && (
          <p className="notice small" style={{ margin: 0 }}>
            Changing your answer: the new one is graded, the earlier one stays in its history.
          </p>
        )}
        {!online ? (
          <p className="notice warn small" role="status" style={{ margin: 0 }}>
            You're offline. Your answer is kept on this device; save it when you're back online.
          </p>
        ) : (
          wasOffline && (
            <p className="notice small" role="status" style={{ margin: 0 }}>
              Back online.{hasAnswer ? " Your draft is still here." : ""}
            </p>
          )
        )}
        <div className="field">
          <span className="row answer-head">
            <label htmlFor={`answer-box-${q.id}`}>Your answer</label>
            <CodeToggle code={codeBox.code} onChange={codeBox.setCode} />
          </span>
          <span className="answer-box">
            <textarea
              id={`answer-box-${q.id}`}
              rows={8}
              maxLength={20000}
              value={draft.text}
              className={codeBox.className}
              spellCheck={codeBox.spellCheck}
              aria-describedby="answer-prompt"
              aria-keyshortcuts={SAVE_KEY_ARIA}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                codeBox.onKeyDown(e);
                if (!e.defaultPrevented) saveKey(e);
              }}
              {...keyHint.boxProps}
            />
            {keyHint.hint}
          </span>
          <CodeHint code={codeBox.code} />
          <span className="hint">The draft stays in this browser until you save it.</span>
        </div>
        <AnswerPhotos photos={photos} />
        <label className="row small">
          <input type="checkbox" checked={openNotes} onChange={(e) => setOpenNotes(e.target.checked)} />I used my notes or the material
        </label>
        {save.error && <ErrorNote error={save.error} />}
        <div className={bar ? "row answer-bar" : "row"}>
          {bar && (
            <button type="button" className="btn answer-more" aria-haspopup="dialog" disabled={save.isPending} onClick={() => setMore(true)}>
              More
            </button>
          )}
          <button
            type="submit"
            className="btn primary"
            disabled={!hasAnswer || !online || photos.saving || save.isPending}
            title={`${saveLabel} · ${SAVE_KEY}`}
            aria-keyshortcuts={SAVE_KEY_ARIA}
          >
            {online ? saveLabel : "Save when online"}
          </button>
          {!bar && (hasAnswer || phone) && (
            <button
              type="button"
              className="guess-toggle"
              aria-pressed={markedUnsure}
              title={hasAnswer ? UNSURE_HINT : "Write an answer first, then mark it as unsure."}
              disabled={save.isPending || !hasAnswer}
              onClick={() => setUnsure(!unsure)}
            >
              Unsure
            </button>
          )}
          {!bar && (!hasAnswer || phone) && !changing && (
            <button
              type="button"
              className="btn ghost"
              aria-expanded={hasAnswer ? dropAnswer : undefined}
              disabled={save.isPending || !online}
              onClick={() => (hasAnswer ? setDropAnswer(true) : save.mutate("dont_know"))}
            >
              I don't know
            </button>
          )}
          {!bar && changing && inReview?.onCancel && (
            <button type="button" className="btn ghost" onClick={inReview.onCancel}>
              Keep the saved answer
            </button>
          )}
        </div>
        {bar && (
          <Sheet open={more} label="More choices for this answer" onClose={() => setMore(false)}>
            <button
              type="button"
              className="sheet-row"
              disabled={!hasAnswer || !online || photos.saving || save.isPending}
              onClick={() => {
                setMore(false);
                setUnsure(true);
                unsureNow.current = true;
                save.mutate("answer");
              }}
            >
              Save, but I'm unsure
            </button>
            {!changing && (
              <button
                type="button"
                className="sheet-row"
                disabled={!online || save.isPending}
                onClick={() => {
                  setMore(false);
                  if (hasAnswer) setDropAnswer(true);
                  else save.mutate("dont_know");
                }}
              >
                I don't know this one
              </button>
            )}
            {!noteOpen && !note.text && (
              <button
                type="button"
                className="sheet-row"
                onClick={() => {
                  setMore(false);
                  setNoteOpen(true);
                }}
              >
                Add a note for your assistant
              </button>
            )}
            {changing && inReview?.onCancel ? (
              <button
                type="button"
                className="sheet-row"
                onClick={() => {
                  setMore(false);
                  inReview.onCancel?.();
                }}
              >
                Keep the saved answer
              </button>
            ) : (
              !changing &&
              inReview?.onSkip && (
                <button
                  type="button"
                  className="sheet-row"
                  onClick={() => {
                    setMore(false);
                    inReview.onSkip?.();
                  }}
                >
                  Skip for now
                </button>
              )
            )}
          </Sheet>
        )}
        {inReview &&
          (noteOpen || note.text ? (
            <label className="field">
              Note for your assistant
              <textarea rows={2} maxLength={1000} value={note.text} onChange={(e) => setNote(e.target.value)} onKeyDown={saveKey} />
              <span className="hint">Not graded and not part of your answer. Your assistant reads it when it grades.</span>
            </label>
          ) : (
            !bar && (
              <p className="small" style={{ margin: 0 }}>
                <button type="button" className="linklike" onClick={() => setNoteOpen(true)}>
                  + Add a note for your assistant
                </button>
              </p>
            )
          ))}
        {hasAnswer && dropAnswer && (
          <div className="notice small row" role="group" aria-label="Replace your answer with I don't know">
            <span>Save “I don't know” instead of what you wrote? Your text is not kept.</span>
            <button type="button" className="btn small" disabled={save.isPending || !online} onClick={() => save.mutate("dont_know")}>
              Yes, I don't know
            </button>
            <button type="button" className="btn small ghost" onClick={() => setDropAnswer(false)}>
              Keep my answer
            </button>
          </div>
        )}
      </form>
    </Card>
  );
}

// ---------------------------------------------------------------- summary of what was just taught

interface SummarySaved {
  note_id: string | null;
}

export function SummaryPage() {
  const [params] = useSearchParams();
  const courseId = params.get("course") ?? "";
  const wanted = (params.get("concepts") ?? "").split(",").filter(Boolean);
  // After `#`, which a browser does not send: they stay out of server and proxy logs. Older links have them before it.
  const words = new URLSearchParams(useLocation().hash.slice(1));
  const title = (words.get("title") ?? params.get("title") ?? "").slice(0, 200);
  const covered = words.get("covered") ?? params.get("covered");
  const concepts = useQuery({
    queryKey: ["courses", courseId, "concepts"],
    queryFn: () => get<ConceptRow[]>(`/courses/${courseId}/concepts`),
    enabled: Boolean(courseId),
  });
  if (!courseId || wanted.length === 0 || !title) {
    return (
      <div className="page">
        <PageHead title="Summarise what you learned" />
        <p className="notice warn">This link is incomplete. Ask your assistant for the summary link again.</p>
      </div>
    );
  }
  return (
    <div className="page">
      <PageHead title="Summarise what you learned" sub="In your own words. It is saved exactly as you write it, as your note, and the topics count as studied." />
      <Async q={concepts}>
        {(rows) => {
          const chosen = rows.filter((c) => wanted.includes(c.id));
          if (chosen.length === 0) return <p className="notice warn">These topics are not in this course. Ask your assistant for the link again.</p>;
          return <SummaryForm courseId={courseId} title={title} covered={covered} concepts={chosen} />;
        }}
      </Async>
    </div>
  );
}

/** In Chat: the summary form ChatGPT asked for after teaching a chunk. */
export function ChatSummaryForm({
  courseId,
  conceptIds,
  title,
  covered,
  onSaved,
}: {
  courseId: string;
  conceptIds: string[];
  title: string;
  covered: string | null;
  onSaved: () => void;
}) {
  const concepts = useQuery({ queryKey: ["courses", courseId, "concepts"], queryFn: () => get<ConceptRow[]>(`/courses/${courseId}/concepts`) });
  return (
    <Async q={concepts}>
      {(rows) => {
        const chosen = rows.filter((c) => conceptIds.includes(c.id));
        if (chosen.length === 0) return <p className="notice warn small">These topics are no longer in the course.</p>;
        return <SummaryForm courseId={courseId} title={title} covered={covered} concepts={chosen} onSaved={onSaved} />;
      }}
    </Async>
  );
}

function SummaryForm({
  courseId,
  title,
  covered,
  concepts,
  onSaved,
}: {
  courseId: string;
  title: string;
  covered: string | null;
  concepts: ConceptRow[];
  onSaved?: () => void;
}) {
  const qc = useQueryClient();
  const [draft, setText, clearDraft] = useDraft(`rs-summary-draft:${courseId}:${title}`);
  const [done, setDone] = useState<SummarySaved | null>(null);
  const [savedText, setSavedText] = useState("");
  const save = useMutation({
    mutationFn: () =>
      request<SummarySaved>("/learning", {
        key: draft.key,
        json: { course_id: courseId, concept_ids: concepts.map((c) => c.id), title, text: draft.text, client_request_id: draft.key },
      }),
    onSuccess: (s) => {
      setSavedText(draft.text);
      clearDraft();
      setDone(s);
      void qc.invalidateQueries({ queryKey: keys.dashboard });
      void qc.invalidateQueries({ queryKey: keys.course(courseId) });
      onSaved?.();
    },
  });

  if (done && onSaved) {
    return (
      <div className="stack chat-form-saved" style={{ gap: 8 }}>
        <p className="tiny muted" style={{ margin: 0 }}>
          Summary · {title}
        </p>
        <div className="chat-form-answer pre" aria-label="Your summary">
          {savedText}
        </div>
        <p className="notice small" role="status" style={{ margin: 0 }}>
          {done.note_id ? "Your summary was saved as a note" : "Saved"}; these topics now count as studied. ChatGPT was told.
        </p>
      </div>
    );
  }
  if (done) {
    return (
      <Card title="Saved">
        <BackToAssistant what={done.note_id ? "Your summary was saved as a note; these topics now count as studied." : "These topics now count as studied."} />
      </Card>
    );
  }

  return (
    <Card title={title} meta={covered ?? undefined}>
      <form
        className="stack"
        style={{ gap: 12 }}
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <div className="row" style={{ flexWrap: "wrap", gap: 6 }} aria-label="Topics">
          {concepts.map((c) => (
            <span key={c.id} className="chip">
              {c.term}
            </span>
          ))}
        </div>
        <label className="field">
          Your summary
          <textarea rows={10} maxLength={200000} value={draft.text} onChange={(e) => setText(e.target.value)} />
          <span className="hint">You may leave it empty; the topics still count as studied. The draft stays in this browser until you save it.</span>
        </label>
        {save.error && <ErrorNote error={save.error} />}
        <div>
          <button type="submit" className="btn primary" disabled={save.isPending}>
            {onSaved ? "Save and send to ChatGPT" : "Save summary"}
          </button>
        </div>
      </form>
    </Card>
  );
}
