import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { API, get, request } from "../api";
import type { AudioPlayback, CourseColor } from "../types";

/** Speeds the speed button cycles through (approved player, 2026-12-01); the server accepts these and 1.75. */
export const SPEEDS = [1, 1.25, 1.5, 2, 0.75] as const;
const SAVE_EVERY_MS = 15_000;
const SPEED_KEY = "rs-audio-speed";

export interface Track {
  id: string;
  title: string;
  course: string;
  color: CourseColor | null;
  duration: number | null;
}

export interface AudioState {
  track: Track | null;
  time: number;
  duration: number;
  paused: boolean;
  speed: number;
  /** Where playback was picked up after loading (cleared on the first seek). */
  resumedAt: number | null;
}

export interface AudioControls extends AudioState {
  load: (track: Track, opts?: { autoplay?: boolean; at?: number }) => void;
  toggle: () => void;
  play: () => void;
  pause: () => void;
  seek: (to: number) => void;
  skip: (by: number) => void;
  cycleSpeed: () => void;
  stop: () => void;
  /** The phone's full-screen player is open. */
  expanded: boolean;
  expand: (open: boolean) => void;
}

export function nextSpeed(speed: number): number {
  const at = SPEEDS.findIndex((s) => s === speed);
  return SPEEDS[(at + 1) % SPEEDS.length] ?? 1;
}

function storedSpeed(): number {
  try {
    const v = Number(localStorage.getItem(SPEED_KEY));
    return (SPEEDS as readonly number[]).includes(v) || v === 1.75 ? v : 1;
  } catch {
    return 1;
  }
}

const Ctx = createContext<AudioControls | null>(null);

export function useAudio(): AudioControls | null {
  return useContext(Ctx);
}

/** One audio element for the whole app, so a recording keeps playing while the learner moves between pages (the
 *  mini player shows it), with the phone's lock-screen and headphone controls (Media Session). The place and speed
 *  are saved for all the learner's devices; listening is never learning evidence. */
export function AudioProvider({ children }: { children: ReactNode }) {
  const el = useRef<HTMLAudioElement>(null);
  const qc = useQueryClient();
  const [state, setState] = useState<AudioState>({
    track: null,
    time: 0,
    duration: 0,
    paused: true,
    speed: 1,
    resumedAt: null,
  });
  const track = useRef<Track | null>(null);
  const pending = useRef<{
    at: number | null;
    speed: number;
    autoplay: boolean;
    resume: boolean;
  } | null>(null);
  const lastSaved = useRef(0);
  const ready = useRef(false);
  const [expanded, expand] = useState(false);

  const save = useCallback(
    (keepalive = false) => {
      const a = el.current;
      const t = track.current;
      if (!a || !t || !ready.current) return;
      const d =
        Number.isFinite(a.duration) && a.duration > 0 ? a.duration : undefined;
      lastSaved.current = Date.now();
      void request(`/sources/${t.id}/playback`, {
        method: "PUT",
        json: {
          position_seconds: Math.min(a.currentTime, 86_400),
          speed: a.playbackRate,
          duration_seconds: d,
        },
        keepalive,
      })
        .then(() => {
          if (d && (!t.duration || Math.abs(t.duration - d) > 1)) {
            t.duration = d;
            void qc.invalidateQueries({ queryKey: ["source", t.id] });
          }
        })
        .catch(() => undefined); // a missed save only costs the resume point
    },
    [qc],
  );

  const load = useCallback(
    (next: Track, opts: { autoplay?: boolean; at?: number } = {}) => {
      const a = el.current;
      if (!a) return;
      if (track.current?.id === next.id) {
        if (opts.at !== undefined) a.currentTime = opts.at;
        if (opts.autoplay) void a.play().catch(() => undefined);
        return;
      }
      if (track.current) save();
      track.current = next;
      ready.current = false;
      pending.current = null;
      setState({
        track: next,
        time: opts.at ?? 0,
        duration: next.duration ?? 0,
        paused: true,
        speed: storedSpeed(),
        resumedAt: null,
      });
      const id = next.id;
      void get<AudioPlayback>(`/sources/${id}/playback`)
        .catch(() => null)
        .then((p) => {
          if (track.current?.id !== id) return;
          pending.current = {
            at: opts.at ?? p?.position_seconds ?? null,
            speed: p?.updated_at ? p.speed : storedSpeed(),
            autoplay: !!opts.autoplay,
            resume: opts.at === undefined,
          };
          a.src = `${API}/sources/${id}/audio`;
          a.load();
        });
    },
    [save],
  );

  function onMetadata() {
    const a = el.current;
    const p = pending.current;
    if (!a || !p) return;
    pending.current = null;
    a.playbackRate = p.speed;
    let resumedAt: number | null = null;
    if (
      p.at !== null &&
      p.at > (p.resume ? 5 : 0) &&
      p.at < a.duration - (p.resume ? 5 : 0)
    ) {
      a.currentTime = p.at;
      resumedAt = p.resume ? p.at : null;
    }
    ready.current = true;
    setState((s) => ({
      ...s,
      duration: a.duration,
      time: a.currentTime,
      speed: p.speed,
      resumedAt,
    }));
    if (p.autoplay) void a.play().catch(() => undefined);
    const t = track.current;
    if (t && (!t.duration || Math.abs(t.duration - a.duration) > 1)) save();
  }

  const controls = useMemo<AudioControls>(() => {
    const a = () => el.current;
    return {
      ...state,
      expanded,
      expand,
      load,
      play: () =>
        void a()
          ?.play()
          .catch(() => undefined),
      pause: () => a()?.pause(),
      toggle: () => {
        const x = a();
        if (!x || !track.current) return;
        if (x.paused) void x.play().catch(() => undefined);
        else x.pause();
      },
      seek: (to: number) => {
        const x = a();
        if (!x || !ready.current) return;
        const end = Number.isFinite(x.duration) ? x.duration : to;
        x.currentTime = Math.max(0, Math.min(to, end));
        setState((s) => ({ ...s, time: x.currentTime, resumedAt: null }));
      },
      skip: (by: number) => {
        const x = a();
        if (!x || !ready.current) return;
        const end = Number.isFinite(x.duration)
          ? x.duration
          : x.currentTime + by;
        x.currentTime = Math.max(0, Math.min(x.currentTime + by, end));
        setState((s) => ({ ...s, time: x.currentTime, resumedAt: null }));
      },
      cycleSpeed: () => {
        const x = a();
        const next = nextSpeed(x?.playbackRate ?? state.speed);
        if (x) x.playbackRate = next;
        try {
          localStorage.setItem(SPEED_KEY, String(next)); // the choice is kept for the next recording
        } catch {
          /* private mode: the speed is still saved for this file */
        }
        setState((s) => ({ ...s, speed: next }));
        save();
      },
      stop: () => {
        const x = a();
        save(true);
        x?.pause();
        expand(false);
        track.current = null;
        ready.current = false;
        if (x) {
          x.removeAttribute("src");
          x.load();
        }
        setState({
          track: null,
          time: 0,
          duration: 0,
          paused: true,
          speed: 1,
          resumedAt: null,
        });
      },
    };
  }, [state, expanded, load, save]);

  // Save when the page goes away, and the lock screen / headphone controls (Media Session).
  useEffect(() => {
    const leave = () => save(true);
    window.addEventListener("pagehide", leave);
    return () => window.removeEventListener("pagehide", leave);
  }, [save]);

  useEffect(() => {
    const ms =
      typeof navigator !== "undefined" ? navigator.mediaSession : undefined;
    if (!ms || !state.track) return;
    try {
      ms.metadata = new MediaMetadata({
        title: state.track.title,
        artist: state.track.course,
        album: "RecallSpring",
      });
      const handlers: [MediaSessionAction, MediaSessionActionHandler][] = [
        ["play", () => controls.play()],
        ["pause", () => controls.pause()],
        ["seekbackward", (d) => controls.skip(-(d.seekOffset ?? 15))],
        ["seekforward", (d) => controls.skip(d.seekOffset ?? 30)],
        [
          "seekto",
          (d) => d.seekTime !== undefined && controls.seek(d.seekTime),
        ],
      ];
      for (const [action, fn] of handlers) ms.setActionHandler(action, fn);
    } catch {
      /* older browsers: the page's own controls still work */
    }
  }, [state.track, controls]);

  useEffect(() => {
    const ms =
      typeof navigator !== "undefined" ? navigator.mediaSession : undefined;
    if (!ms?.setPositionState || !state.track || !(state.duration > 0)) return;
    try {
      ms.setPositionState({
        duration: state.duration,
        position: Math.min(state.time, state.duration),
        playbackRate: state.speed,
      });
    } catch {
      /* ignored: a position outside the length while seeking */
    }
  }, [state.track, state.duration, state.time, state.speed]);

  return (
    <Ctx.Provider value={controls}>
      {children}
      <audio
        ref={el}
        preload="metadata"
        hidden
        onLoadedMetadata={onMetadata}
        onTimeUpdate={(e) => {
          const x = e.currentTarget;
          setState((s) =>
            Math.abs(s.time - x.currentTime) < 0.2
              ? s
              : { ...s, time: x.currentTime },
          );
          if (!x.paused && Date.now() - lastSaved.current > SAVE_EVERY_MS)
            save();
        }}
        onPlay={() => setState((s) => ({ ...s, paused: false }))}
        onPause={() => {
          setState((s) => ({ ...s, paused: true }));
          save();
        }}
        onSeeked={() => save()}
        onEnded={() => save()}
        onDurationChange={(e) => {
          const d = e.currentTarget.duration;
          if (Number.isFinite(d)) setState((s) => ({ ...s, duration: d }));
        }}
        onRateChange={(e) => {
          const r = e.currentTarget.playbackRate;
          setState((s) => (s.speed === r ? s : { ...s, speed: r }));
        }}
      />
    </Ctx.Provider>
  );
}
