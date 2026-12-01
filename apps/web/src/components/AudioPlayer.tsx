import {
  IconPlayerPauseFilled,
  IconPlayerPlayFilled,
  IconRotate,
  IconRotateClockwise,
  IconWaveSine,
  IconX,
} from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { Link, useLocation } from "react-router";
import { get, request } from "../api";
import { mediaTime } from "../format";
import { useCourses, useSources } from "../queries";
import type {
  AudioPlayback,
  AudioTranscript,
  Source,
  TranscriptCue,
} from "../types";
import {
  AudioProvider,
  useAudio,
  type AudioControls,
  type Track,
} from "./AudioEngine";
import { cc } from "./organise";
import { Card, ErrorNote } from "./ui";

export { nextSpeed } from "./AudioEngine";

const TRANSCRIPT_KINDS = new Set(["subtitles", "text", "markdown"]);

interface Waveform {
  state: "ready" | "preparing" | "unavailable";
  peaks: number[];
  duration: number | null;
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

/** `count` bar heights (0-100) from the server's 400 peaks; an even bar when there are none. */
export function bars(peaks: number[], count: number): number[] {
  if (peaks.length === 0) return Array.from({ length: count }, () => 34);
  return Array.from({ length: count }, (_, i) => {
    const from = Math.floor((i * peaks.length) / count);
    const to = Math.max(from + 1, Math.floor(((i + 1) * peaks.length) / count));
    return Math.max(8, ...peaks.slice(from, to));
  });
}

function titleOf(filename: string): string {
  return filename.replace(/\.[a-z0-9]{2,5}$/i, "");
}

/** An audio file's page: the player in the course colour, then the transcript. Works without the app shell (one
 *  player of its own) so the page can be shown on its own too. */
export function AudioBody({ s }: { s: Source }) {
  return useAudio() ? (
    <AudioPage s={s} />
  ) : (
    <AudioProvider>
      <AudioPage s={s} />
    </AudioProvider>
  );
}

function useTrack(s: Source): Track {
  const courses = useCourses();
  const course = (courses.data ?? []).find((c) => c.id === s.course_id);
  return {
    id: s.id,
    title: titleOf(s.filename),
    course: course?.title ?? "",
    color: course?.color ?? null,
    duration: s.duration_seconds ?? null,
  };
}

function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el?.closest?.(
    "input, textarea, select, [contenteditable='true'], [role='slider']",
  );
}

function AudioPage({ s }: { s: Source }) {
  const player = useAudio() as AudioControls;
  const track = useTrack(s);
  const current = player.track?.id === s.id;
  const saved = useQuery({
    queryKey: ["playback", s.id],
    queryFn: () => get<AudioPlayback>(`/sources/${s.id}/playback`),
    enabled: !current,
  });
  const wave = useQuery({
    queryKey: ["waveform", s.id],
    queryFn: () => get<Waveform>(`/sources/${s.id}/waveform`),
    refetchInterval: (q) =>
      q.state.data?.state === "preparing" && q.state.dataUpdateCount < 40
        ? 3000
        : false,
  });

  // Open the recording in the app's player unless another one is playing right now.
  useEffect(() => {
    if (!player.track || (player.track.id !== s.id && player.paused))
      player.load(track);
  }, [s.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const duration =
    (current && player.duration) ||
    wave.data?.duration ||
    s.duration_seconds ||
    0;
  const time = current ? player.time : (saved.data?.position_seconds ?? 0);
  const speed = current ? player.speed : (saved.data?.speed ?? 1);
  const paused = current ? player.paused : true;

  function seek(to: number, play = false) {
    if (current) {
      player.seek(to);
      if (play) player.play();
    } else player.load(track, { at: to, autoplay: play });
  }
  function toggle() {
    if (current) player.toggle();
    else player.load(track, { autoplay: true });
  }
  function skip(by: number) {
    if (current) player.skip(by);
    else seek(Math.max(0, time + by));
  }

  const keys = useRef({
    toggle,
    skip,
    cycle: () => current && player.cycleSpeed(),
  });
  keys.current = { toggle, skip, cycle: () => current && player.cycleSpeed() };
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (
        e.defaultPrevented ||
        e.ctrlKey ||
        e.metaKey ||
        e.altKey ||
        typing(e.target)
      )
        return;
      const onButton = !!(e.target as HTMLElement | null)?.closest?.(
        "button, a",
      );
      if (e.key === " " && !onButton) {
        e.preventDefault();
        keys.current.toggle();
      } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        keys.current.skip(e.key === "ArrowLeft" ? -15 : 30);
      } else if ((e.key === "s" || e.key === "S") && !e.shiftKey) {
        keys.current.cycle();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const left = Math.max(0, duration - time);
  return (
    <>
      <section className={`audio-card ${cc(track.color)}`} aria-label="Player">
        <div className="audio-head">
          <div className="audio-cover" aria-hidden="true">
            <IconWaveSine size={30} stroke={1.75} />
          </div>
          <div style={{ minWidth: 0 }}>
            <div className="audio-title">{track.title}</div>
            <div className="audio-sub">
              {[track.course, duration ? mediaTime(duration) : null]
                .filter(Boolean)
                .join(" · ")}
            </div>
          </div>
        </div>
        <Scrub
          peaks={wave.data?.peaks ?? []}
          time={time}
          duration={duration}
          title={track.title}
          onSeek={(t) => seek(t)}
        />
        <div className="audio-times">
          <span>{mediaTime(time)}</span>
          <span>−{mediaTime(left)}</span>
        </div>
        <div className="audio-ctrl">
          <button
            type="button"
            className="audio-pill"
            onClick={() => (current ? player.cycleSpeed() : player.load(track))}
            title="Speed (S)"
            aria-label={`Speed ${speed}×, change`}
          >
            {speed}×
          </button>
          <div className="audio-mid">
            <button
              type="button"
              className="audio-round"
              onClick={() => skip(-15)}
              title="Back 15 s (←)"
              aria-label="Back 15 seconds"
            >
              <IconRotate size={30} stroke={1.75} aria-hidden="true" />
              <small aria-hidden="true">15</small>
            </button>
            <button
              type="button"
              className="audio-round audio-big"
              onClick={toggle}
              title="Play or pause (Space)"
              aria-label={paused ? "Play" : "Pause"}
            >
              {paused ? (
                <IconPlayerPlayFilled size={28} aria-hidden="true" />
              ) : (
                <IconPlayerPauseFilled size={28} aria-hidden="true" />
              )}
            </button>
            <button
              type="button"
              className="audio-round"
              onClick={() => skip(30)}
              title="Forward 30 s (→)"
              aria-label="Forward 30 seconds"
            >
              <IconRotateClockwise size={30} stroke={1.75} aria-hidden="true" />
              <small aria-hidden="true">30</small>
            </button>
          </div>
          <span />
        </div>
      </section>
      {current && player.resumedAt !== null && (
        <p className="small muted audio-note" role="status">
          Resumed at {mediaTime(player.resumedAt)} ·{" "}
          <button
            type="button"
            className="link-button"
            onClick={() => player.seek(0)}
          >
            Start over
          </button>
        </p>
      )}
      <p className="tiny muted audio-note">
        Your place and speed are kept for all your devices. Listening does not
        change grades or review dates.
      </p>
      <TranscriptCard s={s} time={time} onSeek={(t) => seek(t, true)} />
    </>
  );
}

/** The waveform is the bar: press anywhere and drag; a bubble shows the time under the pointer. Keyboard: ← → 15 s,
 *  Page Up/Down a minute, Home/End. */
function Scrub({
  peaks,
  time,
  duration,
  title,
  onSeek,
}: {
  peaks: number[];
  time: number;
  duration: number;
  title: string;
  onSeek: (t: number) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [count, setCount] = useState(110);
  const [drag, setDrag] = useState<number | null>(null);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([entry]) => {
      const w = entry?.contentRect.width ?? 0;
      if (w > 0) setCount(Math.max(40, Math.min(160, Math.round(w / 5))));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const heights = bars(peaks, count);
  const shown = drag ?? time;
  const frac = duration > 0 ? Math.min(1, shown / duration) : 0;
  const at = (x: number) => {
    const r = box.current?.getBoundingClientRect();
    return r && r.width > 0
      ? Math.max(0, Math.min(1, (x - r.left) / r.width)) * duration
      : 0;
  };
  const tip = drag ?? hover;

  function key(e: ReactKeyboardEvent) {
    const steps: Record<string, number> = {
      ArrowLeft: -15,
      ArrowRight: 15,
      PageDown: -60,
      PageUp: 60,
    };
    if (e.key in steps)
      onSeek(Math.max(0, Math.min(duration, time + (steps[e.key] ?? 0))));
    else if (e.key === "Home") onSeek(0);
    else if (e.key === "End") onSeek(Math.max(0, duration - 1));
    else return;
    e.preventDefault();
  }

  return (
    <div
      ref={box}
      className={`audio-scrub${drag !== null ? " drag" : ""}`}
      role="slider"
      tabIndex={0}
      aria-label={`Position in ${title}`}
      aria-valuemin={0}
      aria-valuemax={Math.round(duration)}
      aria-valuenow={Math.round(shown)}
      aria-valuetext={`${mediaTime(shown)} of ${mediaTime(duration)}`}
      onKeyDown={key}
      onPointerDown={(e) => {
        if (!duration) return;
        e.currentTarget.setPointerCapture?.(e.pointerId);
        setDrag(at(e.clientX));
      }}
      onPointerMove={(e) => {
        if (drag !== null) setDrag(at(e.clientX));
        else if (e.pointerType === "mouse") setHover(at(e.clientX));
      }}
      onPointerUp={(e) => {
        if (drag === null) return;
        onSeek(at(e.clientX));
        setDrag(null);
      }}
      onPointerCancel={() => setDrag(null)}
      onPointerLeave={() => setHover(null)}
    >
      <div className="audio-wave" aria-hidden="true">
        {heights.map((h, i) => (
          <i
            key={i}
            className={(i + 0.5) / count <= frac ? "on" : undefined}
            style={{ height: `${h}%` }}
          />
        ))}
      </div>
      <div
        className="audio-headline"
        style={{ left: `${frac * 100}%` }}
        aria-hidden="true"
      />
      {tip !== null && duration > 0 && (
        <div
          className="audio-tip"
          style={{ left: `${(tip / duration) * 100}%` }}
          aria-hidden="true"
        >
          {mediaTime(tip)}
        </div>
      )}
    </div>
  );
}

/** The small player shown on every other page while a recording is loaded: play/pause, +30 s and close. */
export function MiniPlayer() {
  const player = useAudio();
  const path = useLocation().pathname;
  if (!player?.track || path === `/library/${player.track.id}`) return null;
  const t = player.track;
  const frac = player.duration > 0 ? player.time / player.duration : 0;
  return (
    <div
      className={`mini-player ${cc(t.color)}`}
      role="region"
      aria-label="Now playing"
    >
      <button
        type="button"
        className="mini-round"
        onClick={player.toggle}
        aria-label={player.paused ? `Play ${t.title}` : `Pause ${t.title}`}
      >
        {player.paused ? (
          <IconPlayerPlayFilled size={18} aria-hidden="true" />
        ) : (
          <IconPlayerPauseFilled size={18} aria-hidden="true" />
        )}
      </button>
      <Link to={`/library/${t.id}`} className="mini-text">
        <span className="mini-title">{t.title}</span>
        <span className="mini-meta">
          {mediaTime(player.time)}
          {player.duration ? ` / ${mediaTime(player.duration)}` : ""} ·{" "}
          {player.speed}×
        </span>
      </Link>
      <button
        type="button"
        className="mini-round soft"
        onClick={() => player.skip(30)}
        aria-label="Forward 30 seconds"
        title="Forward 30 s"
      >
        <IconRotateClockwise size={26} stroke={1.5} aria-hidden="true" />
        <small aria-hidden="true">30</small>
      </button>
      <button
        type="button"
        className="mini-close"
        onClick={player.stop}
        aria-label="Close the player"
      >
        <IconX size={16} aria-hidden="true" />
      </button>
      <div
        className="mini-progress"
        style={{ width: `${frac * 100}%` }}
        aria-hidden="true"
      />
    </div>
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
