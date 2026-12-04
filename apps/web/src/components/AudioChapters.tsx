import { IconPlus, IconX } from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { get, request } from "../api";
import { mediaTime } from "../format";
import type {
  AudioChapter,
  AudioPlayback,
  AudioTranscript,
  AudioWaveform,
  Source,
  TranscriptConcept,
} from "../types";
import { StudyIn } from "./StudyIn";
import { Card, Confirm, ErrorNote } from "./ui";

/** Audio step 3 (2026-12-02): the Chapters card (from the file, the transcript's headings, the learner's own, or an
 *  assistant's suggestion to accept, edit or dismiss) and "Check what stuck" after listening. */

const ORIGIN: Record<string, string> = {
  yours: "yours",
  file: "from the file",
  transcript: "from the transcript",
};

interface Draft {
  start: number;
  title: string;
}

function draftOf(chapters: AudioChapter[]): Draft[] {
  return chapters.map((c) => ({ start: c.start, title: c.title }));
}

/** A draft with a chapter added at `at` (in time order); the first chapter always starts at 0. */
export function addAt(draft: Draft[], at: number): Draft[] {
  const start = Math.round(at * 10) / 10;
  if (draft.some((d) => Math.abs(d.start - start) < 1)) return draft;
  const base = draft.length === 0 ? [{ start: 0, title: "Chapter 1" }] : draft;
  if (start < 1) return base;
  return [...base, { start, title: `Chapter ${base.length + 1}` }].sort(
    (a, b) => a.start - b.start,
  );
}

export function ChaptersCard({
  s,
  wave,
  time,
  list,
  timedTranscript,
}: {
  s: Source;
  wave: AudioWaveform | undefined;
  time: number;
  /** the list of chapters in force, drawn by the player (progress, click to play) */
  list: ReactNode;
  timedTranscript: boolean;
}) {
  const qc = useQueryClient();
  const chapters = wave?.chapters ?? [];
  const suggested = wave?.suggested ?? null;
  const [draft, setDraft] = useState<Draft[] | null>(null);
  const [fromSuggestion, setFromSuggestion] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);

  const done = (view: AudioWaveform) => {
    qc.setQueryData(["waveform", s.id], view);
    setDraft(null);
    setConfirmReset(false);
  };
  const save = useMutation({
    mutationFn: (body: { chapters: Draft[]; accept_suggestion: boolean }) =>
      request<AudioWaveform>(`/sources/${s.id}/chapters`, {
        method: "PUT",
        json: body,
      }),
    onSuccess: done,
  });
  const reset = useMutation({
    mutationFn: () =>
      request<AudioWaveform>(`/sources/${s.id}/chapters`, {
        method: "DELETE",
      }),
    onSuccess: done,
  });
  const dismiss = useMutation({
    mutationFn: () =>
      request<AudioWaveform>(`/sources/${s.id}/chapters/suggestion`, {
        method: "DELETE",
      }),
    onSuccess: done,
  });
  const error = save.error ?? reset.error ?? dismiss.error;
  const busy = save.isPending || reset.isPending || dismiss.isPending;

  function edit(from: AudioChapter[], suggestion: boolean) {
    setFromSuggestion(suggestion);
    setDraft(draftOf(from));
  }

  if (draft) {
    const ok = draft.length >= 2;
    return (
      <Card id="audio-chapters" title="Edit chapters" meta={`${draft.length} chapters`}>
        {error && <ErrorNote error={error} />}
        <ol className="chapter-edit">
          {draft.map((d, i) => (
            <li key={`${d.start}-${i}`}>
              <span className="audio-chapter-no" aria-hidden="true">
                {i + 1}
              </span>
              <input
                value={d.title}
                maxLength={120}
                aria-label={`Title of chapter ${i + 1}, from ${mediaTime(d.start)}`}
                onChange={(e) =>
                  setDraft(
                    draft.map((x, k) =>
                      k === i ? { ...x, title: e.target.value } : x,
                    ),
                  )
                }
              />
              <span className="chapter-edit-time">{mediaTime(d.start)}</span>
              {i > 0 ? (
                <button
                  type="button"
                  className="icon-button"
                  aria-label={`Remove chapter ${i + 1}`}
                  onClick={() => setDraft(draft.filter((_, k) => k !== i))}
                >
                  <IconX size={16} aria-hidden="true" />
                </button>
              ) : (
                <span />
              )}
            </li>
          ))}
        </ol>
        <div className="row chapter-edit-actions">
          <button
            type="button"
            className="btn small"
            onClick={() => setDraft(addAt(draft, time))}
            disabled={time < 1}
          >
            <IconPlus size={15} aria-hidden="true" /> Chapter at {mediaTime(time)}
          </button>
          <span className="spacer" />
          <button
            type="button"
            className="btn small ghost"
            onClick={() => setDraft(null)}
          >
            Cancel
          </button>
          <button
            type="button"
            className="btn small primary"
            disabled={!ok || busy}
            onClick={() =>
              save.mutate({
                chapters: draft,
                accept_suggestion: fromSuggestion && !!suggested,
              })
            }
          >
            Save
          </button>
        </div>
        <p className="tiny muted">
          {ok
            ? "“Chapter at” uses where you are in the player. Titles and removing only; to move a start, play to the spot and add a chapter there."
            : "Play to where the next chapter starts and add it there: chapters need at least two."}
        </p>
      </Card>
    );
  }

  if (suggested && suggested.length > 0) {
    return (
      <Card
        id="audio-chapters"
        tint
        title={
          <>
            Chapters <span className="tag-suggested">Suggested</span>
          </>
        }
        meta={`by ${wave?.suggested_by ?? "your assistant"} · from the transcript`}
      >
        {error && <ErrorNote error={error} />}
        <ol className="chapter-preview">
          {suggested.map((c, i) => (
            <li key={i}>
              <span className="audio-chapter-no" aria-hidden="true">
                {i + 1}
              </span>
              <span>{c.title}</span>
              <span className="chapter-edit-time">{mediaTime(c.start)}</span>
            </li>
          ))}
        </ol>
        <div className="row chapter-edit-actions">
          <button
            type="button"
            className="btn small primary"
            disabled={busy}
            onClick={() =>
              save.mutate({ chapters: draftOf(suggested), accept_suggestion: true })
            }
          >
            Accept
          </button>
          <button
            type="button"
            className="btn small"
            onClick={() => edit(suggested, true)}
          >
            Edit
          </button>
          <button
            type="button"
            className="btn small ghost"
            disabled={busy}
            onClick={() => dismiss.mutate()}
          >
            Dismiss
          </button>
        </div>
        <p className="tiny muted">
          They are shown on the waveform as a preview. Nothing is saved until
          you accept.
          {chapters.length > 0 &&
            ` Accepting replaces the chapters ${ORIGIN[wave?.chapters_origin ?? ""] ?? ""}.`}
        </p>
      </Card>
    );
  }

  if (chapters.length > 0) {
    const back = wave?.own_chapters;
    return (
      <Card
        id="audio-chapters"
        title="Chapters"
        meta={ORIGIN[wave?.chapters_origin ?? ""]}
        action={
          <button
            type="button"
            className="link-button small"
            onClick={() => edit(chapters, false)}
          >
            Edit
          </button>
        }
      >
        {error && <ErrorNote error={error} />}
        {list}
        {wave?.chapters_origin === "yours" && back && (
          <p className="tiny muted" style={{ marginTop: 8 }}>
            <button
              type="button"
              className="link-button"
              onClick={() => setConfirmReset(true)}
            >
              Use the {back === "file" ? "file’s" : "transcript’s"} chapters
            </button>
          </p>
        )}
        <Confirm
          open={confirmReset}
          title="Use the other chapters?"
          confirmLabel={`Use the ${back === "file" ? "file’s" : "transcript’s"} chapters`}
          busy={reset.isPending}
          onConfirm={() => reset.mutate()}
          onClose={() => setConfirmReset(false)}
        >
          <p>
            Your own chapters are put away and the{" "}
            {back === "file" ? "file’s" : "transcript’s"} chapters are shown
            instead. Your chapters are kept in the history.
          </p>
        </Confirm>
      </Card>
    );
  }

  return (
    <Card id="audio-chapters" title="Chapters">
      {error && <ErrorNote error={error} />}
      <p className="small muted">
        This recording has no chapters.{" "}
        {timedTranscript
          ? "Your assistant can suggest them from the transcript, or add your own while you listen."
          : "Add your own while you listen: play to where a part starts and add a chapter there."}
      </p>
      <div className="row chapter-edit-actions">
        <button
          type="button"
          className="btn small"
          disabled={time < 1}
          onClick={() => {
            setFromSuggestion(false);
            setDraft(addAt([], time));
          }}
        >
          <IconPlus size={15} aria-hidden="true" /> Chapter at {mediaTime(time)}
        </button>
        {timedTranscript && (
          <StudyIn
            course={{ id: s.course_id, title: "" }}
            ask={{ label: "Suggest chapters", message: suggestMessage(s) }}
            quiet
          />
        )}
      </div>
    </Card>
  );
}

function titleOf(s: Source): string {
  return s.filename.replace(/\.[a-z0-9]{2,5}$/i, "");
}

export function suggestMessage(s: Source): string {
  return `Suggest chapters for the recording "${titleOf(s)}" (source_id ${s.id}, course_id ${s.course_id}): read its timed transcript (transcript_source_id) and propose chapters where the topic changes, each with its start time and a short title, with suggest_audio_chapters. I will accept them in RecallSpring.`;
}

type Scope = "heard" | "chapter" | "whole";

function lastIndex<T>(items: T[], ok: (item: T) => boolean): number {
  for (let i = items.length - 1; i >= 0; i--) if (ok(items[i] as T)) return i;
  return -1;
}

/** The concepts of a part of the recording; concepts without times count only for the whole recording, unless no
 *  concept has times. */
export function conceptsIn(
  concepts: TranscriptConcept[],
  from: number,
  to: number,
  whole: boolean,
): TranscriptConcept[] {
  const timed = concepts.some((c) => c.start !== null);
  if (whole || !timed) return concepts;
  return concepts.filter(
    (c) => c.start !== null && c.start < to && (c.end ?? Infinity) > from,
  );
}

export function stuckMessage(
  s: Source,
  from: number,
  to: number,
  whole: boolean,
  terms: string[],
): string {
  const part = whole
    ? "the whole recording"
    : `the part from ${mediaTime(from)} to ${mediaTime(to)}`;
  const head = `Check what stuck from the recording "${titleOf(s)}" (source_id ${s.id}, course_id ${s.course_id}), ${part}. Read that part of its transcript (transcript_source_id ${s.transcript_source_id}, get_source_section).`;
  const ask = terms.length
    ? ` Ask me 3 open questions on these concepts, one at a time, at Bloom 2–3, and grade each answer from the transcript: ${terms.join(", ")}.`
    : " It has no concepts yet: first propose the concepts of that part with the sections they come from (create_concepts) and ask me to confirm them, then ask me 3 open questions on them, one at a time, at Bloom 2–3, and grade each answer from the transcript.";
  return `${head}${ask} Do not tell me the answers before I answer. If the transcript does not support a grade, say so.`;
}

export function CheckWhatStuck({
  s,
  time,
  duration,
  chapters,
  current,
}: {
  s: Source;
  time: number;
  duration: number;
  chapters: AudioChapter[];
  current: boolean;
}) {
  const playback = useQuery({
    queryKey: ["playback", s.id, "furthest"],
    queryFn: () => get<AudioPlayback>(`/sources/${s.id}/playback`),
  });
  const transcript = useQuery({
    queryKey: ["transcript", s.id, s.transcript_source_id ?? null],
    queryFn: () => get<AudioTranscript>(`/sources/${s.id}/transcript`),
    enabled: !!s.transcript_source_id,
  });
  const heard = Math.max(
    playback.data?.furthest_seconds ?? 0,
    current ? time : 0,
  );
  const [scope, setScope] = useState<Scope>("heard");
  const cur = lastIndex(chapters, (c) => c.start <= time + 0.25);
  const chapter = cur >= 0 ? chapters[cur] : undefined;
  const lastHeard = lastIndex(chapters, (c) => c.start < heard);
  const active: Scope =
    scope === "chapter" && !chapter
      ? "whole"
      : scope === "heard" && heard < 1
        ? "whole"
        : scope;
  const [from, to] =
    active === "heard"
      ? [0, heard]
      : active === "chapter" && chapter
        ? [chapter.start, chapter.end]
        : [0, duration];
  const whole = active === "whole";
  const concepts = conceptsIn(transcript.data?.concepts ?? [], from, to, whole);
  const shown = concepts.slice(0, 8);

  return (
    <Card id="audio-stuck" title="After listening">
      <p className="tiny muted" style={{ marginTop: 0 }}>
        Listening is not recall: nothing here changes a grade or a review
        date. Answering does.
      </p>
      {!s.transcript_source_id ? (
        <>
          <button type="button" className="btn small" disabled>
            Check what stuck (3 questions)
          </button>
          <p className="tiny muted">
            Your assistant cannot listen. Transcribe the recording or link a
            transcript (subtitles or text) to check what stuck.
          </p>
        </>
      ) : (
        <>
          <fieldset className="stuck-scope">
            <legend className="sr-only">What to check</legend>
            {heard >= 1 && (
              <label>
                <input
                  type="radio"
                  name={`stuck-${s.id}`}
                  checked={active === "heard"}
                  onChange={() => setScope("heard")}
                />{" "}
                What you heard{" "}
                <span className="muted small">
                  0:00–{mediaTime(heard)}
                  {lastHeard >= 0 &&
                    ` · chapter${lastHeard > 0 ? `s 1–${lastHeard + 1}` : " 1"}`}
                </span>
              </label>
            )}
            {chapter && (
              <label>
                <input
                  type="radio"
                  name={`stuck-${s.id}`}
                  checked={active === "chapter"}
                  onChange={() => setScope("chapter")}
                />{" "}
                This chapter{" "}
                <span className="muted small">
                  {cur + 1} · {chapter.title}
                </span>
              </label>
            )}
            <label>
              <input
                type="radio"
                name={`stuck-${s.id}`}
                checked={active === "whole"}
                onChange={() => setScope("whole")}
              />{" "}
              The whole recording{" "}
              {duration > 0 && (
                <span className="muted small">{mediaTime(duration)}</span>
              )}
            </label>
          </fieldset>
          <div className="chips stuck-concepts">
            {shown.length > 0 ? (
              <>
                {shown.map((c) => (
                  <span key={c.id} className="chip">
                    {c.term}
                  </span>
                ))}
                {concepts.length > shown.length && (
                  <span className="chip">
                    +{concepts.length - shown.length}
                  </span>
                )}
              </>
            ) : (
              <span className="chip chip-suggested">
                your assistant suggests them first
              </span>
            )}
          </div>
          <StudyIn
            course={{ id: s.course_id, title: "" }}
            ask={{
              label: "Check what stuck (3 questions)",
              message: stuckMessage(
                s,
                from,
                to,
                whole,
                concepts.map((c) => c.term),
              ),
            }}
          />
          <p className="tiny muted">
            {shown.length > 0
              ? "Concepts of this course whose source is this transcript. Your assistant asks three open questions, one at a time, and grades them as usual."
              : "This part has no concepts yet. Your assistant first proposes them from the transcript with their place in it; you confirm them, then the questions follow."}
          </p>
        </>
      )}
    </Card>
  );
}
