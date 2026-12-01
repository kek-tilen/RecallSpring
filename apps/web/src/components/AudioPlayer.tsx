import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { API, get, request } from "../api";
import { mediaTime } from "../format";
import { useSources } from "../queries";
import type {
  AudioPlayback,
  AudioTranscript,
  Source,
  TranscriptCue,
} from "../types";
import { Card, ErrorNote } from "./ui";

/** Speeds offered by the one speed button (the server accepts the same list). */
export const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2] as const;
const SAVE_EVERY_MS = 15_000;
const TRANSCRIPT_KINDS = new Set(["subtitles", "text", "markdown"]);

export function nextSpeed(speed: number): number {
  const at = SPEEDS.findIndex((s) => s === speed);
  return SPEEDS[(at + 1) % SPEEDS.length] ?? 1;
}

/** The cue being spoken at `time`: the last one that has started (cues are in time order). */
export function cueAt(cues: TranscriptCue[], time: number): number {
  let lo = 0;
  let hi = cues.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if ((cues[mid]?.start ?? Infinity) <= time) {
      found = mid;
      lo = mid + 1;
    } else hi = mid - 1;
  }
  return found;
}

/** An audio file on its page: play with seeking (phones too), the speed, where the learner stopped (saved for all
 *  their devices) and the linked transcript, which follows the playback. Nothing is transcribed or graded here. */
export function AudioBody({ s }: { s: Source }) {
  const qc = useQueryClient();
  const audio = useRef<HTMLAudioElement>(null);
  const playback = useQuery({
    queryKey: ["playback", s.id],
    queryFn: () => get<AudioPlayback>(`/sources/${s.id}/playback`),
    staleTime: 0,
  });
  const [speed, setSpeed] = useState(1);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState<number | null>(
    s.duration_seconds ?? null,
  );
  const [resumedAt, setResumedAt] = useState<number | null>(null);
  const restored = useRef(false);
  const lastSaved = useRef(0);

  function save(keepalive = false) {
    const el = audio.current;
    if (!el || !restored.current) return;
    const d =
      Number.isFinite(el.duration) && el.duration > 0 ? el.duration : undefined;
    lastSaved.current = Date.now();
    void request(`/sources/${s.id}/playback`, {
      method: "PUT",
      json: {
        position_seconds: Math.min(el.currentTime, 86_400),
        speed: el.playbackRate,
        duration_seconds: d,
      },
      keepalive,
    })
      .then(() => {
        // The first length the browser read: the Details card and the material list show it.
        if (d && (!s.duration_seconds || Math.abs(s.duration_seconds - d) > 1))
          void qc.invalidateQueries({ queryKey: ["source", s.id] });
      })
      .catch(() => undefined); // a missed save only costs the resume point
  }

  // Restore the saved place once both the file's length and the saved position are known.
  function restore() {
    const el = audio.current;
    const p = playback.data;
    if (!el || !p || restored.current || !Number.isFinite(el.duration)) return;
    restored.current = true;
    el.playbackRate = p.speed;
    setSpeed(p.speed);
    if (p.position_seconds > 5 && p.position_seconds < el.duration - 5) {
      el.currentTime = p.position_seconds;
      setTime(p.position_seconds);
      setResumedAt(p.position_seconds);
    }
    if (!s.duration_seconds || Math.abs(s.duration_seconds - el.duration) > 1)
      save();
  }
  useEffect(restore, [playback.data]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const leave = () => save(true);
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      save(true);
    };
  }, [s.id]); // eslint-disable-line react-hooks/exhaustive-deps

  function seek(to: number) {
    const el = audio.current;
    if (!el) return;
    el.currentTime = Math.max(
      0,
      Math.min(to, Number.isFinite(el.duration) ? el.duration : to),
    );
    setTime(el.currentTime);
    setResumedAt(null);
  }

  function cycleSpeed() {
    const el = audio.current;
    const next = nextSpeed(speed);
    if (el) el.playbackRate = next;
    setSpeed(next);
    save();
  }

  return (
    <>
      <Card title="Listen" meta={duration ? mediaTime(duration) : undefined}>
        <audio
          ref={audio}
          className="audio-el"
          src={`${API}/sources/${s.id}/audio`}
          preload="metadata"
          controls
          onLoadedMetadata={(e) => {
            const d = e.currentTarget.duration;
            if (Number.isFinite(d)) setDuration(d);
            restore();
          }}
          onTimeUpdate={(e) => {
            setTime(e.currentTarget.currentTime);
            if (
              !e.currentTarget.paused &&
              Date.now() - lastSaved.current > SAVE_EVERY_MS
            )
              save();
          }}
          onPause={() => save()}
          onSeeked={() => save()}
          onEnded={() => save()}
          onRateChange={(e) => setSpeed(e.currentTarget.playbackRate)}
        />
        <div className="row audio-tools">
          <button
            type="button"
            className="btn small"
            onClick={() => seek(time - 15)}
            aria-label="Back 15 seconds"
          >
            −15 s
          </button>
          <button
            type="button"
            className="btn small"
            onClick={() => seek(time + 30)}
            aria-label="Forward 30 seconds"
          >
            +30 s
          </button>
          <button
            type="button"
            className="btn small audio-speed"
            onClick={cycleSpeed}
            aria-label={`Playback speed ${speed}×, change`}
            title="Change speed"
          >
            {speed}×
          </button>
          {resumedAt !== null && (
            <span className="small muted" role="status">
              Resumed at {mediaTime(resumedAt)} ·{" "}
              <button
                type="button"
                className="link-button"
                onClick={() => seek(0)}
              >
                Start over
              </button>
            </span>
          )}
        </div>
        {playback.error && <ErrorNote error={playback.error} />}
        <p className="tiny muted" style={{ marginTop: 10 }}>
          Your place and speed are kept for all your devices. Listening does not
          change grades or review dates.
        </p>
      </Card>
      <TranscriptCard
        s={s}
        time={time}
        onSeek={(t) => {
          seek(t);
          void audio.current?.play().catch(() => undefined);
        }}
      />
    </>
  );
}

function TranscriptCard({
  s,
  time,
  onSeek,
}: {
  s: Source;
  time: number;
  onSeek: (t: number) => void;
}) {
  const qc = useQueryClient();
  const transcript = useQuery({
    queryKey: ["transcript", s.id, s.transcript_source_id ?? null],
    queryFn: () => get<AudioTranscript>(`/sources/${s.id}/transcript`),
    enabled: !!s.transcript_source_id,
  });
  const sources = useSources(s.course_id, true);
  const candidates = (sources.data ?? []).filter(
    (x) => TRANSCRIPT_KINDS.has(x.kind) && !x.hidden,
  );
  const link = useMutation({
    mutationFn: (id: string | null) =>
      request<Source>(`/sources/${s.id}/transcript`, {
        method: "PUT",
        json: { transcript_source_id: id },
      }),
    onSuccess: (updated) => {
      qc.setQueryData(["source", s.id], updated);
      void qc.invalidateQueries({ queryKey: ["transcript", s.id] });
    },
  });
  const [follow, setFollow] = useState(true);
  const list = useRef<HTMLOListElement>(null);
  const t = transcript.data;
  const current = t?.timed ? cueAt(t.cues, time) : -1;

  useEffect(() => {
    if (!follow || current < 0 || !list.current) return;
    const item = list.current.children[current] as HTMLElement | undefined;
    if (!item) return;
    const box = list.current;
    const top = item.offsetTop - box.offsetTop;
    if (
      top < box.scrollTop ||
      top + item.offsetHeight > box.scrollTop + box.clientHeight
    ) {
      box.scrollTo({
        top: Math.max(0, top - box.clientHeight / 3),
        behavior: "smooth",
      });
    }
  }, [current, follow]);

  const picker = (
    <label className="row small transcript-pick">
      <span className="sr-only">Transcript file</span>
      <select
        value={s.transcript_source_id ?? ""}
        disabled={link.isPending}
        onChange={(e) => link.mutate(e.target.value || null)}
      >
        <option value="">None</option>
        {candidates.map((x) => (
          <option key={x.id} value={x.id}>
            {x.filename}
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <Card title="Transcript" action={picker}>
      {link.error && <ErrorNote error={link.error} />}
      {!s.transcript_source_id ? (
        <p className="small muted">
          {candidates.length > 0
            ? "Choose the subtitles or text file of this recording. Your assistant can then read it and cite it by time."
            : "No transcript yet. Add the recording's subtitles (.vtt, .srt) or a text transcript (.txt) to this course, then choose it here. RecallSpring does not transcribe audio."}
        </p>
      ) : transcript.isLoading ? (
        <p className="small muted">Loading the transcript…</p>
      ) : transcript.error ? (
        <ErrorNote error={transcript.error} />
      ) : t && t.timed ? (
        <>
          <label className="row tiny muted" style={{ gap: 6, marginBottom: 8 }}>
            <input
              type="checkbox"
              checked={follow}
              onChange={(e) => setFollow(e.target.checked)}
            />
            Follow the playback
          </label>
          <ol className="transcript" ref={list}>
            {t.cues.map((c, i) => (
              <li key={i} aria-current={i === current ? "true" : undefined}>
                <button
                  type="button"
                  className="transcript-time"
                  onClick={() => onSeek(c.start)}
                  aria-label={`Play from ${mediaTime(c.start)}`}
                >
                  {mediaTime(c.start)}
                </button>
                <span>
                  {c.speaker && <strong>{c.speaker}: </strong>}
                  {c.text}
                </span>
              </li>
            ))}
          </ol>
        </>
      ) : t ? (
        <>
          <p className="tiny muted">
            This transcript has no times, so it does not follow the playback.
          </p>
          <div className="transcript plain">
            {t.paragraphs.map((p, i) => (
              <p key={i}>{p}</p>
            ))}
          </div>
        </>
      ) : null}
    </Card>
  );
}
