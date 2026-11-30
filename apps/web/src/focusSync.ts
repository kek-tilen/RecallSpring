/**
 * The Focus timer in sync across the learner's devices (2026-11-30, docs/06 → Focus). Pure helpers; the provider in
 * components/Pomodoro.tsx does the requests.
 *
 * RecallSpring keeps one shared timer state with a change number (`revision`). Each device still counts the seconds
 * itself from the end time. Times on the wire are the server's epoch milliseconds: a device converts with its clock
 * offset (server time minus its own), so a phone whose clock is off still ends the block with the others.
 */

import type { PomodoroSettings, RunState } from "./pomodoro";

export interface WireLengths {
  focus: number;
  short: number;
  long: number;
  rounds: number;
  auto_start: boolean;
}

export interface WireState {
  phase: RunState["phase"];
  round: number;
  status: RunState["status"];
  total_ms: number;
  remaining_ms: number;
  ends_at: number | null;
  block_id: string | null;
  block_started_at: number | null;
  focused_ms: number;
  running_since: number | null;
  paused_at: number | null;
  course_id: string | null;
  lengths: WireLengths;
}

export interface TimerView {
  revision: number;
  state: WireState | null;
  server_time: number;
}

export type SharedSettings = Pick<PomodoroSettings, "focus" | "short" | "long" | "rounds" | "autoStart">;

const SYNC_KEY = "rs-pomodoro-sync"; // "off": this device keeps its own timer
const REV_KEY = "rs-pomodoro-rev"; // the change number this browser last saw; missing = not joined yet

export function readSyncOn(): boolean {
  try {
    return localStorage.getItem(SYNC_KEY) !== "off";
  } catch {
    return true;
  }
}

export function saveSyncOn(on: boolean): void {
  try {
    if (on) localStorage.removeItem(SYNC_KEY);
    else localStorage.setItem(SYNC_KEY, "off");
  } catch {
    /* storage unavailable */
  }
}

export function readRev(): number | null {
  try {
    const raw = localStorage.getItem(REV_KEY);
    const n = raw === null ? NaN : Number(raw);
    return Number.isInteger(n) && n >= 0 ? n : null;
  } catch {
    return null;
  }
}

export function saveRev(rev: number | null): void {
  try {
    if (rev === null) localStorage.removeItem(REV_KEY);
    else localStorage.setItem(REV_KEY, String(rev));
  } catch {
    /* storage unavailable */
  }
}

const num = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const numOrNull = (v: unknown): boolean => v === null || num(v);
const strOrNull = (v: unknown): boolean => v === null || typeof v === "string";

function isState(s: unknown): s is WireState {
  if (!s || typeof s !== "object") return false;
  const w = s as Record<string, unknown>;
  const l = w.lengths as Record<string, unknown> | undefined;
  return (
    (w.phase === "focus" || w.phase === "short" || w.phase === "long") &&
    (w.status === "idle" || w.status === "running" || w.status === "paused") &&
    num(w.round) &&
    num(w.total_ms) &&
    num(w.remaining_ms) &&
    num(w.focused_ms) &&
    numOrNull(w.ends_at) &&
    numOrNull(w.block_started_at) &&
    numOrNull(w.running_since) &&
    numOrNull(w.paused_at) &&
    strOrNull(w.block_id) &&
    strOrNull(w.course_id) &&
    !!l &&
    num(l.focus) &&
    num(l.short) &&
    num(l.long) &&
    num(l.rounds) &&
    typeof l.auto_start === "boolean" &&
    (w.status !== "running" || num(w.ends_at))
  );
}

/** A server answer we can use; anything else (an old server, a proxy page) is ignored. */
export function isView(v: unknown): v is TimerView {
  if (!v || typeof v !== "object") return false;
  const t = v as Record<string, unknown>;
  return num(t.revision) && num(t.server_time) && (t.state === null || isState(t.state));
}

/** Server time minus this device's time, from one request (half the round trip counted on each side). */
export function clockOffset(serverTime: number, sentAt: number, receivedAt: number): number {
  return Math.round(serverTime - (sentAt + receivedAt) / 2);
}

const toServer = (ms: number | null, offset: number) => (ms === null ? null : Math.round(ms + offset));
const toLocal = (ms: number | null, offset: number) => (ms === null ? null : Math.round(ms - offset));

export function toWire(run: RunState, settings: PomodoroSettings, offset: number): WireState {
  return {
    phase: run.phase,
    round: run.round,
    status: run.status,
    total_ms: run.totalMs,
    remaining_ms: Math.min(run.remainingMs, run.totalMs),
    ends_at: toServer(run.endsAt, offset),
    block_id: run.blockId,
    block_started_at: toServer(run.blockStartedAt, offset),
    focused_ms: Math.max(0, Math.round(run.focusedMs)),
    running_since: toServer(run.runningSince, offset),
    paused_at: toServer(run.pausedAt, offset),
    course_id: run.courseId,
    lengths: {
      focus: settings.focus,
      short: settings.short,
      long: settings.long,
      rounds: settings.rounds,
      auto_start: settings.autoStart,
    },
  };
}

export function fromWire(w: WireState, offset: number): { run: RunState; shared: SharedSettings } {
  return {
    run: {
      phase: w.phase,
      round: w.round,
      status: w.status,
      totalMs: w.total_ms,
      endsAt: toLocal(w.ends_at, offset),
      remainingMs: w.remaining_ms,
      blockId: w.block_id,
      blockStartedAt: toLocal(w.block_started_at, offset),
      focusedMs: w.focused_ms,
      runningSince: toLocal(w.running_since, offset),
      pausedAt: toLocal(w.paused_at, offset),
      courseId: w.course_id,
    },
    shared: {
      focus: w.lengths.focus,
      short: w.lengths.short,
      long: w.lengths.long,
      rounds: w.lengths.rounds,
      autoStart: w.lengths.auto_start,
    },
  };
}

export function sharedDiffers(s: PomodoroSettings, shared: SharedSettings): boolean {
  return (
    s.focus !== shared.focus ||
    s.short !== shared.short ||
    s.long !== shared.long ||
    s.rounds !== shared.rounds ||
    s.autoStart !== shared.autoStart
  );
}

export type Change = "started" | "resumed" | "paused" | "skipped_break" | "skipped_focus" | "reset" | "course" | "settings";

const CHANGE_TEXT: Record<Change, string> = {
  started: "Started",
  resumed: "Resumed",
  paused: "Paused",
  skipped_break: "Skipped to the break",
  skipped_focus: "Skipped to focus",
  reset: "Reset",
  course: "Course changed",
  settings: "Timer settings changed",
};

/**
 * What another device did, from the state this device had to the one it now takes. Null when nothing worth
 * saying changed, or when the phase simply ran out (every device sees that end by itself).
 */
export function describeChange(before: RunState, after: RunState, now: number): Change | null {
  const samePhase = before.phase === after.phase && before.round === after.round && before.blockId === after.blockId;
  if (!samePhase) {
    const ranOut = before.status === "running" && before.endsAt !== null && before.endsAt <= now + 1500;
    if (ranOut) return null;
    if (after.phase !== "focus") return "skipped_break";
    if (after.status === "running") return "started";
    if (before.phase === "focus") return "reset";
    return after.round === 1 && before.phase === "short" ? "reset" : "skipped_focus";
  }
  if (before.status !== after.status) {
    if (after.status === "running") return before.status === "paused" ? "resumed" : "started";
    if (after.status === "paused") return "paused";
    return "reset";
  }
  if (before.courseId !== after.courseId) return "course";
  return null;
}

export function changeText(change: Change): string {
  return `${CHANGE_TEXT[change]} on another device.`;
}

/** What the learner's refused button would have done, for "Press again if you still want to …". */
export type Action = "start" | "pause" | "resume" | "skip" | "reset" | "change the course" | "change the timer settings" | "start focus";
