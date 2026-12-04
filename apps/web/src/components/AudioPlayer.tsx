import {
  IconArrowsMaximize,
  IconChevronDown,
  IconListDetails,
  IconPlayerPauseFilled,
  IconPlayerPlayFilled,
  IconWaveSine,
  IconX,
} from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Fragment,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { get, request } from "../api";
import { mediaTime } from "../format";
import { useCourses, useSources } from "../queries";
import type {
  AudioChapter,
  AudioPlayback,
  AudioTranscript,
  AudioWaveform,
  Source,
  TranscriptCue,
} from "../types";
import { ChaptersCard, CheckWhatStuck } from "./AudioChapters";
import {
  AudioProvider,
  useAudio,
  type AudioControls,
  type Track,
} from "./AudioEngine";
import { Card, ErrorNote } from "./ui";
import { Transcribe } from "./Transcription";

export { nextSpeed } from "./AudioEngine";

const TRANSCRIPT_KINDS = new Set(["subtitles", "text", "markdown"]);
const PHONE = "(max-width: 860px)";
const PANEL_KEY = "rs-audio-panel";

/** A chapter: from the file, the transcript's headings, the learner's own, or an assistant's suggestion. */
export type Chapter = AudioChapter;
type Waveform = AudioWaveform;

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

/** The chapter playing at `time` (the first one before it starts). */
export function chapterAt(chapters: Chapter[], time: number): number {
  if (chapters.length === 0) return -1;
  return Math.max(
    0,
    cueAt(chapters as unknown as TranscriptCue[], time + 0.25),
  );
}

/** Where "next" or "previous chapter" goes from `time`; null at the ends. A step back within the first 3 s of a
 *  chapter goes to the one before, otherwise to the start of this one (like a music player). */
export function chapterTarget(
  chapters: Chapter[],
  time: number,
  dir: 1 | -1,
): number | null {
  const at = chapterAt(chapters, time);
  if (at < 0) return null;
  if (dir === 1) return chapters[at + 1]?.start ?? null;
  const here = chapters[at] as Chapter;
  if (time - here.start > 3) return here.start;
  return chapters[at - 1]?.start ?? (time > 0 ? 0 : null);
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

function isPhone(): boolean {
  return typeof window !== "undefined" && !!window.matchMedia?.(PHONE).matches;
}

function usePhone(): boolean {
  const [phone, setPhone] = useState(isPhone);
  useEffect(() => {
    const mq = window.matchMedia?.(PHONE);
    if (!mq?.addEventListener) return;
    const on = () => setPhone(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return phone;
}

function useWaveform(id: string) {
  return useQuery({
    queryKey: ["waveform", id],
    queryFn: () => get<Waveform>(`/sources/${id}/waveform`),
    refetchInterval: (q) =>
      q.state.data?.state === "preparing" && q.state.dataUpdateCount < 40
        ? 3000
        : false,
  });
}

function useTranscript(s: Source | undefined) {
  return useQuery({
    queryKey: ["transcript", s?.id, s?.transcript_source_id ?? null],
    queryFn: () => get<AudioTranscript>(`/sources/${s?.id}/transcript`),
    enabled: !!s?.transcript_source_id,
  });
}

/** An audio file's page: the player in the theme's colours, the chapters and the transcript. Works without the app
 *  shell (one player of its own) so the page can be shown on its own too. */
export function AudioBody({ s }: { s: Source }) {
  return useAudio() ? (
    <AudioPage s={s} />
  ) : (
    <AudioProvider>
      <AudioPage s={s} />
      <MiniPlayer />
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

interface KeyActions {
  toggle: () => void;
  skip: (by: number) => void;
  chapter: (dir: 1 | -1) => void;
  cycle: () => void;
  close?: () => void;
}

/** Space plays or pauses, ← → skip, Shift+← → change the chapter, S the speed; never while typing. */
function usePlayerKeys(enabled: boolean, actions: KeyActions) {
  const ref = useRef({ enabled, actions });
  ref.current = { enabled, actions };
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const { enabled: on, actions: a } = ref.current;
      if (!on) return;
      if (e.key === "Escape" && a.close) {
        a.close();
        return;
      }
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
        a.toggle();
      } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        const dir = e.key === "ArrowLeft" ? -1 : 1;
        if (e.shiftKey) a.chapter(dir);
        else a.skip(dir === -1 ? -15 : 30);
      } else if ((e.key === "s" || e.key === "S") && !e.shiftKey) {
        a.cycle();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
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
  const wave = useWaveform(s.id);
  // A suggestion waiting for the learner is previewed on the waveform until it is accepted or dismissed.
  const chapters = wave.data?.suggested ?? wave.data?.chapters ?? [];
  const transcript = useTranscript(s);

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
  function chapter(dir: 1 | -1) {
    const to = chapterTarget(chapters, time, dir);
    if (to !== null) seek(to);
  }

  usePlayerKeys(!(current && player.expanded), {
    toggle,
    skip,
    chapter,
    cycle: () => current && player.cycleSpeed(),
  });

  const left = Math.max(0, duration - time);
  const next = chapterTarget(chapters, time, 1);
  return (
    <>
      <section className="audio-card" aria-label="Player">
        <div className="audio-head">
          <div className="audio-cover" aria-hidden="true">
            <IconWaveSine size={30} stroke={1.75} />
          </div>
          <div style={{ minWidth: 0, flex: 1 }}>
            <div className="audio-title">{track.title}</div>
            <div className="audio-sub">
              {[track.course, duration ? mediaTime(duration) : null]
                .filter(Boolean)
                .join(" · ")}
            </div>
          </div>
          <button
            type="button"
            className="audio-round audio-expand"
            onClick={() => {
              if (!current) player.load(track);
              player.expand(true);
            }}
            aria-label="Full screen player"
            title="Full screen"
          >
            <IconArrowsMaximize size={20} stroke={1.75} aria-hidden="true" />
          </button>
        </div>
        <ChapterLine chapters={chapters} time={time} />
        <Scrub
          peaks={wave.data?.peaks ?? []}
          chapters={chapters}
          time={time}
          duration={duration}
          title={track.title}
          onSeek={(t) => seek(t)}
          onChapter={chapter}
        />
        <div className="audio-times">
          <span>{mediaTime(time)}</span>
          <span>−{mediaTime(left)}</span>
        </div>
        <Controls
          speed={speed}
          paused={paused}
          onSpeed={() => (current ? player.cycleSpeed() : player.load(track))}
          onToggle={toggle}
          onSkip={skip}
          right={
            chapters.length > 0 ? (
              <NextChapter
                disabled={next === null}
                onClick={() => chapter(1)}
              />
            ) : undefined
          }
        />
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
      <ChaptersCard
        s={s}
        wave={wave.data}
        time={time}
        timedTranscript={!!transcript.data?.timed}
        list={
          <ChapterList
            chapters={chapters}
            time={time}
            onSeek={(t) => seek(t, true)}
          />
        }
      />
      <CheckWhatStuck
        s={s}
        time={time}
        duration={duration}
        chapters={chapters}
        current={current}
      />
      <TranscriptCard
        s={s}
        time={time}
        chapters={chapters}
        onSeek={(t) => seek(t, true)}
      />
    </>
  );
}

/** "Chapter 2 of 4 · Title" and how much of it is left, above the waveform. */
function ChapterLine({
  chapters,
  time,
}: {
  chapters: Chapter[];
  time: number;
}) {
  const at = chapterAt(chapters, time);
  const c = chapters[at];
  if (!c) return null;
  return (
    <div className="audio-now">
      <span className="audio-now-name">
        Chapter {at + 1} of {chapters.length} · <b>{c.title}</b>
      </span>
      <span className="audio-now-left">
        {mediaTime(Math.max(0, c.end - Math.max(time, c.start)))} left in
        chapter
      </span>
    </div>
  );
}

function NextChapter({
  disabled,
  onClick,
}: {
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      className="audio-pill audio-pill-end"
      onClick={onClick}
      disabled={disabled}
      title="Next chapter (Shift+→)"
      aria-label="Next chapter"
    >
      Next
      <span className="audio-pill-long">{" "}chapter</span>
      {" ›"}
    </button>
  );
}

/** Back 15 s / forward 30 s: the arrow head at the top of the circle, the number alone in the middle. */
function SkipIcon({ back, size = 32 }: { back?: boolean; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {back ? (
        <>
          <path d="M9.2 7.6A11 11 0 1 1 5 16" />
          <path d="M9.6 2.8 9.2 7.6 14 8.2" />
        </>
      ) : (
        <>
          <path d="M22.8 7.6A11 11 0 1 0 27 16" />
          <path d="M22.4 2.8 22.8 7.6 18 8.2" />
        </>
      )}
      <text
        x={back ? 16.5 : 15.5}
        y={20.2}
        textAnchor="middle"
        fill="currentColor"
        stroke="none"
        fontSize={10}
        fontWeight={800}
        fontFamily="system-ui, 'Segoe UI', sans-serif"
      >
        {back ? 15 : 30}
      </text>
    </svg>
  );
}

/** Speed, −15 s, play/pause and +30 s: the same row on the page and in the full-screen player. */
function Controls({
  speed,
  paused,
  onSpeed,
  onToggle,
  onSkip,
  right,
}: {
  speed: number;
  paused: boolean;
  onSpeed: () => void;
  onToggle: () => void;
  onSkip: (by: number) => void;
  right?: ReactNode;
}) {
  return (
    <div className="audio-ctrl">
      <button
        type="button"
        className="audio-pill"
        onClick={onSpeed}
        title="Speed (S)"
        aria-label={`Speed ${speed}×, change`}
      >
        {speed}×
      </button>
      <div className="audio-mid">
        <button
          type="button"
          className="audio-round"
          onClick={() => onSkip(-15)}
          title="Back 15 s (←)"
          aria-label="Back 15 seconds"
        >
          <SkipIcon back />
        </button>
        <button
          type="button"
          className="audio-round audio-big"
          onClick={onToggle}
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
          onClick={() => onSkip(30)}
          title="Forward 30 s (→)"
          aria-label="Forward 30 seconds"
        >
          <SkipIcon />
        </button>
      </div>
      {right ?? <span />}
    </div>
  );
}

/** The waveform is the bar: press anywhere and drag; a bubble shows the time (and chapter) under the pointer.
 *  Chapters are gaps in it. Keyboard: ← → 15 s, Shift+← → a chapter, Page Up/Down a minute, Home/End. */
function Scrub({
  peaks,
  chapters,
  time,
  duration,
  title,
  onSeek,
  onChapter,
}: {
  peaks: number[];
  chapters: Chapter[];
  time: number;
  duration: number;
  title: string;
  onSeek: (t: number) => void;
  onChapter: (dir: 1 | -1) => void;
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
  const gaps = new Set<number>();
  if (duration > 0)
    for (const c of chapters.slice(1)) {
      // two bars wide, so a chapter break does not read as a pause in the speech
      const at = Math.min(count - 1, Math.floor((c.start / duration) * count));
      gaps.add(at);
      if (at > 0) gaps.add(at - 1);
    }
  const shown = drag ?? time;
  const frac = duration > 0 ? Math.min(1, shown / duration) : 0;
  const at = (x: number) => {
    const r = box.current?.getBoundingClientRect();
    return r && r.width > 0
      ? Math.max(0, Math.min(1, (x - r.left) / r.width)) * duration
      : 0;
  };
  const tip = drag ?? hover;
  const tipChapter = tip !== null ? chapters[chapterAt(chapters, tip)] : null;

  function key(e: ReactKeyboardEvent) {
    if (
      e.shiftKey &&
      chapters.length > 0 &&
      (e.key === "ArrowLeft" || e.key === "ArrowRight")
    ) {
      onChapter(e.key === "ArrowLeft" ? -1 : 1);
      e.preventDefault();
      return;
    }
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

  const nowChapter = chapters[chapterAt(chapters, shown)];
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
      aria-valuetext={`${mediaTime(shown)} of ${mediaTime(duration)}${nowChapter ? `, ${nowChapter.title}` : ""}`}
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
            className={
              gaps.has(i) ? "gap" : (i + 0.5) / count <= frac ? "on" : undefined
            }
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
          {tipChapter ? ` · ${tipChapter.title}` : ""}
        </div>
      )}
    </div>
  );
}

/** The chapters with their start and length and how much of each has been heard; a click plays from its start. */
function ChapterList({
  chapters,
  time,
  onSeek,
}: {
  chapters: Chapter[];
  time: number;
  onSeek: (t: number) => void;
}) {
  const cur = chapterAt(chapters, time);
  return (
    <ol className="audio-chapters">
      {chapters.map((c, i) => {
        const heard =
          i < cur
            ? 1
            : i > cur
              ? 0
              : Math.min(
                  1,
                  Math.max(0, (time - c.start) / (c.end - c.start || 1)),
                );
        return (
          <li key={i} className={i < cur ? "done" : i === cur ? "cur" : ""}>
            <button
              type="button"
              onClick={() => onSeek(c.start)}
              aria-current={i === cur ? "true" : undefined}
              aria-label={`Play chapter ${i + 1}, ${c.title}, from ${mediaTime(c.start)}`}
            >
              <span className="audio-chapter-no" aria-hidden="true">
                {i + 1}
              </span>
              <span className="audio-chapter-title">{c.title}</span>
              <span className="audio-chapter-meta">
                {mediaTime(c.start)} · {mediaTime(c.end - c.start)}
              </span>
              <span className="audio-chapter-bar" aria-hidden="true">
                <span style={{ width: `${heard * 100}%` }} />
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

/** The transcript's lines: timed ones are buttons that play from their time, highlight the line being spoken and follow it (unless `follow` is off), with
 *  the chapters as small headings between them; untimed ones are plain text. */
function TranscriptLines({
  t,
  time,
  chapters,
  follow,
  onSeek,
}: {
  t: AudioTranscript;
  time: number;
  chapters: Chapter[];
  follow: boolean;
  onSeek: (t: number) => void;
}) {
  const list = useRef<HTMLOListElement>(null);
  const current = t.timed ? cueAt(t.cues, time) : -1;

  useEffect(() => {
    const box = list.current;
    if (!follow || current < 0 || !box) return;
    const item = box.querySelector<HTMLElement>(`[data-cue="${current}"]`);
    if (!item) return;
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

  if (!t.timed)
    return (
      <div className="transcript plain">
        {t.paragraphs.map((p, i) => (
          <p key={i}>{p}</p>
        ))}
      </div>
    );

  let next = 0; // the next chapter heading to place
  return (
    <ol className="transcript" ref={list}>
      {t.cues.map((c, i) => {
        const heads: ReactNode[] = [];
        while (
          next < chapters.length &&
          (chapters[next] as Chapter).start <= c.start + 0.25
        ) {
          const ch = chapters[next] as Chapter;
          heads.push(
            <li key={`h${next}`} className="transcript-chapter">
              {next + 1} · {ch.title}
            </li>,
          );
          next += 1;
        }
        return (
          <Fragment key={i}>
            {heads}
            <li
              data-cue={i}
              className={i < current ? "past" : undefined}
              aria-current={i === current ? "true" : undefined}
            >
              <button
                type="button"
                className="transcript-line"
                onClick={() => onSeek(c.start)}
                title={`Play from ${mediaTime(c.start)}`}
              >
                <span className="transcript-time">{mediaTime(c.start)}</span>{" "}
                <span>
                  {c.speaker && <strong>{c.speaker}: </strong>}
                  {c.text}
                </span>
              </button>
            </li>
          </Fragment>
        );
      })}
    </ol>
  );
}

function storedPanel(): "chapters" | "transcript" {
  try {
    return localStorage.getItem(PANEL_KEY) === "chapters"
      ? "chapters"
      : "transcript";
  } catch {
    return "transcript";
  }
}

/** The full-screen player (approved mockups, 2026-12-01). On a phone: opened from the small player or the card's
 *  button; swipe down or the chevron closes it, swipe up or the list button opens the recording's page at its
 *  chapters and transcript. On a computer: the player on the left and the chapters and transcript on the right as
 *  two tabs (or the one there is); with neither, the player alone in the middle. Esc closes it. */
function FullPlayer({ player }: { player: AudioControls }) {
  const t = player.track as Track;
  const phone = usePhone();
  const navigate = useNavigate();
  const path = useLocation().pathname;
  const source = useQuery({
    queryKey: ["source", t.id],
    queryFn: () => get<Source>(`/sources/${t.id}`),
  });
  const wave = useWaveform(t.id);
  const transcript = useTranscript(source.data);
  const chapters = wave.data?.chapters ?? [];
  const hasTranscript = !!source.data?.transcript_source_id;
  const panel = !phone && (chapters.length > 0 || hasTranscript);
  const [tab, setTab] = useState(storedPanel);
  const shownTab =
    chapters.length === 0 ? "transcript" : !hasTranscript ? "chapters" : tab;
  const [follow, setFollow] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  const swipe = useRef<{ y: number; id: number } | null>(null);
  const [pull, setPull] = useState(0);

  const close = () => player.expand(false);
  function chapter(dir: 1 | -1) {
    const to = chapterTarget(chapters, player.time, dir);
    if (to !== null) player.seek(to);
  }
  function playFrom(at: number) {
    player.seek(at);
    player.play();
  }
  function choose(next: "chapters" | "transcript") {
    setTab(next);
    try {
      localStorage.setItem(PANEL_KEY, next);
    } catch {
      /* private mode: the tab is not remembered */
    }
  }
  function toPage() {
    close();
    const page = `/library/${t.id}`;
    if (path !== page) navigate(page);
    const target = chapters.length > 0 ? "audio-chapters" : "audio-transcript";
    // The page may still be loading: wait for the card, then let the page settle before scrolling.
    let tries = 0;
    const find = () => {
      const card = document.getElementById(target);
      if (card)
        window.setTimeout(
          () => card.scrollIntoView({ block: "start" }), // instant: a smooth scroll is cancelled by the ending swipe
          250,
        );
      else if (++tries < 30) window.setTimeout(find, 100);
    };
    window.setTimeout(find, 100);
  }

  usePlayerKeys(true, {
    toggle: player.toggle,
    skip: player.skip,
    chapter,
    cycle: player.cycleSpeed,
    close,
  });

  useEffect(() => {
    const back = document.activeElement as HTMLElement | null;
    box.current?.focus({ preventScroll: true });
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = overflow;
      back?.focus?.({ preventScroll: true });
    };
  }, []);

  const duration = player.duration || wave.data?.duration || t.duration || 0;
  const next = chapterTarget(chapters, player.time, 1);
  const swipeHandlers = phone
    ? {
        onPointerDown: (e: ReactPointerEvent) => {
          if ((e.target as HTMLElement).closest(".audio-scrub, button, a"))
            return;
          swipe.current = { y: e.clientY, id: e.pointerId };
        },
        onPointerMove: (e: ReactPointerEvent) => {
          const s = swipe.current;
          if (s && s.id === e.pointerId) setPull(Math.max(0, e.clientY - s.y));
        },
        onPointerUp: (e: ReactPointerEvent) => {
          const s = swipe.current;
          swipe.current = null;
          setPull(0);
          if (!s) return;
          const dy = e.clientY - s.y;
          if (dy > 90 || dy < -70) {
            // The sheet goes away under the pointer: the click that may follow must not land on the page below.
            const swallow = (c: MouseEvent) => {
              c.stopPropagation();
              c.preventDefault();
            };
            window.addEventListener("click", swallow, {
              capture: true,
              once: true,
            });
            window.setTimeout(
              () =>
                window.removeEventListener("click", swallow, {
                  capture: true,
                }),
              400,
            );
          }
          if (dy > 90) close();
          else if (dy < -70) toPage();
        },
        onPointerCancel: () => {
          swipe.current = null;
          setPull(0);
        },
      }
    : {};

  return (
    <div
      ref={box}
      tabIndex={-1}
      className={`audio-full${phone ? " phone" : ""}${panel ? " with-panel" : ""}`}
      role="dialog"
      aria-modal="true"
      aria-label={`Player: ${t.title}`}
      style={
        pull > 0
          ? { transform: `translateY(${pull}px)`, transition: "none" }
          : undefined
      }
      {...swipeHandlers}
    >
      {phone ? (
        <button
          type="button"
          className="audio-full-close"
          onClick={close}
          aria-label="Close full screen"
        >
          <span className="audio-full-grab" aria-hidden="true" />
          <IconChevronDown size={22} aria-hidden="true" />
        </button>
      ) : (
        <button
          type="button"
          className="audio-full-x"
          onClick={close}
          aria-label="Close full screen"
        >
          <IconChevronDown size={16} aria-hidden="true" />
          Close · Esc
        </button>
      )}
      <div className="audio-full-player">
        <div className="audio-full-art" aria-hidden="true">
          <IconWaveSine size={84} stroke={1.5} />
        </div>
        <div className="audio-full-title">{t.title}</div>
        <div className="audio-full-sub">
          {[t.course, duration ? mediaTime(duration) : null]
            .filter(Boolean)
            .join(" · ")}
        </div>
        <div className="audio-full-wave">
          <ChapterLine chapters={chapters} time={player.time} />
          <Scrub
            peaks={wave.data?.peaks ?? []}
            chapters={chapters}
            time={player.time}
            duration={duration}
            title={t.title}
            onSeek={player.seek}
            onChapter={chapter}
          />
          <div className="audio-times">
            <span>{mediaTime(player.time)}</span>
            <span>−{mediaTime(Math.max(0, duration - player.time))}</span>
          </div>
        </div>
        <Controls
          speed={player.speed}
          paused={player.paused}
          onSpeed={player.cycleSpeed}
          onToggle={player.toggle}
          onSkip={player.skip}
          right={
            phone ? (
              <button
                type="button"
                className="audio-pill audio-pill-end"
                onClick={toPage}
                aria-label={
                  chapters.length > 0 ? "Chapters and transcript" : "Transcript"
                }
                title={
                  chapters.length > 0 ? "Chapters and transcript" : "Transcript"
                }
              >
                <IconListDetails size={18} aria-hidden="true" />
              </button>
            ) : chapters.length > 0 ? (
              <NextChapter
                disabled={next === null}
                onClick={() => chapter(1)}
              />
            ) : undefined
          }
        />
        <p className="audio-full-hint">
          {phone
            ? `Swipe up: ${chapters.length > 0 ? "chapters and transcript" : "transcript"} · swipe down: keep studying`
            : `Space play/pause · ← → skip${chapters.length > 0 ? " · Shift+← → chapter" : ""} · S speed · Esc close`}
        </p>
      </div>
      {panel && (
        <section
          className="audio-full-panel"
          aria-label={shownTab === "chapters" ? "Chapters" : "Transcript"}
        >
          <div className="audio-full-panel-head">
            {chapters.length > 0 && hasTranscript ? (
              <div className="audio-tabs" role="tablist">
                {(["chapters", "transcript"] as const).map((k) => (
                  <button
                    key={k}
                    type="button"
                    role="tab"
                    aria-selected={shownTab === k}
                    onClick={() => choose(k)}
                  >
                    {k === "chapters" ? "Chapters" : "Transcript"}
                  </button>
                ))}
              </div>
            ) : (
              <h2 className="audio-full-panel-title">
                {shownTab === "chapters" ? "Chapters" : "Transcript"}
              </h2>
            )}
            {shownTab === "transcript" && transcript.data?.timed ? (
              <label className="audio-full-follow">
                <input
                  type="checkbox"
                  checked={follow}
                  onChange={(e) => setFollow(e.target.checked)}
                />
                Follow the playback
              </label>
            ) : shownTab === "chapters" ? (
              <span className="audio-full-src">from the file</span>
            ) : null}
          </div>
          <div className="audio-full-panel-body">
            {shownTab === "chapters" ? (
              <ChapterList
                chapters={chapters}
                time={player.time}
                onSeek={playFrom}
              />
            ) : transcript.error ? (
              <ErrorNote error={transcript.error} />
            ) : transcript.data ? (
              <TranscriptLines
                t={transcript.data}
                time={player.time}
                chapters={chapters}
                follow={follow}
                onSeek={playFrom}
              />
            ) : (
              <p className="audio-full-loading">Loading the transcript…</p>
            )}
          </div>
        </section>
      )}
    </div>
  );
}

/** The small player shown on every other page while a recording is loaded: play/pause, +30 s and close. */
export function MiniPlayer() {
  const player = useAudio();
  const path = useLocation().pathname;
  if (!player?.track) return null;
  if (player.expanded) return <FullPlayer player={player} />;
  if (path === `/library/${player.track.id}`) return null;
  const t = player.track;
  const frac = player.duration > 0 ? player.time / player.duration : 0;
  return (
    <div className="mini-player" role="region" aria-label="Now playing">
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
      <Link
        to={`/library/${t.id}`}
        className="mini-text"
        onClick={(e) => {
          if (!isPhone()) return; // a computer opens the recording's page
          e.preventDefault();
          player.expand(true);
        }}
      >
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
        <SkipIcon size={28} />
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
  chapters,
  onSeek,
}: {
  s: Source;
  time: number;
  chapters: Chapter[];
  onSeek: (t: number) => void;
}) {
  const qc = useQueryClient();
  const transcript = useTranscript(s);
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
      void qc.invalidateQueries({ queryKey: ["waveform", s.id] });
    },
  });
  const [follow, setFollow] = useState(true);
  const t = transcript.data;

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
    <Card id="audio-transcript" title="Transcript" action={picker}>
      {link.error && <ErrorNote error={link.error} />}
      {!s.transcript_source_id ? (
        <div className="stack">
          <p className="small muted" style={{ margin: 0 }}>
            {candidates.length > 0
              ? "No transcript yet. Transcribe it here, or choose its subtitles or text file above. Your assistant can then read it and cite it by time."
              : "No transcript yet. With one you can follow the text, jump to a line, get chapters and ask your assistant about what was said. Transcribe it here, or add its subtitles (.vtt, .srt) or a text transcript (.txt) to this course and choose it above."}
          </p>
          <Transcribe s={s} />
        </div>
      ) : transcript.isLoading ? (
        <p className="small muted">Loading the transcript…</p>
      ) : transcript.error ? (
        <ErrorNote error={transcript.error} />
      ) : t ? (
        <>
          {t.timed ? (
            <label
              className="row tiny muted"
              style={{ gap: 6, marginBottom: 8 }}
            >
              <input
                type="checkbox"
                checked={follow}
                onChange={(e) => setFollow(e.target.checked)}
              />
              Follow the playback
            </label>
          ) : (
            <p className="tiny muted">
              This transcript has no times, so it does not follow the playback.
            </p>
          )}
          <TranscriptLines
            t={t}
            time={time}
            chapters={chapters}
            follow={follow}
            onSeek={onSeek}
          />
        </>
      ) : null}
    </Card>
  );
}
