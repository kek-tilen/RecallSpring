import { useState, type KeyboardEvent, type PointerEvent } from "react";

// Minutes a day as a week of bars (2026-12-05): drag a bar, or pick a day and use − and +, in steps of 15 minutes up
// to 6 hours. Each bar is a slider for the keyboard and screen readers (arrows, Page Up/Down, Home, End).

export const WEEK_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const STEP = 15;
const LIMIT = 360;

export function minutesWords(m: number): string {
  if (m < 60) return `${m} min`;
  return m % 60 ? `${Math.floor(m / 60)} h ${m % 60}` : `${m / 60} h`;
}

export function WeekMinutes({ value, onChange }: { value: number[]; onChange: (next: number[]) => void }) {
  // A day set higher before this chart (up to 12 h) keeps its value; the chart only grows for it.
  const max = Math.max(LIMIT, ...value);
  const [day, setDay] = useState(() => Math.max(0, value.indexOf(Math.max(...value))));
  const top = Math.max(180, Math.max(...value) * 1.15);

  const set = (i: number, m: number) => {
    const next = Math.max(0, Math.min(max, Math.round(m / STEP) * STEP));
    setDay(i);
    if (next !== value[i]) onChange(value.map((v, j) => (j === i ? next : v)));
  };

  const drag = (i: number) => (e: PointerEvent<HTMLSpanElement>) => {
    const track = e.currentTarget;
    const box = track.getBoundingClientRect();
    const scale = top; // fixed while dragging, so the bar follows the pointer
    const bottom = box.bottom;
    const height = box.height - 22 || 1; // the value above the bar takes 22 px
    const at = (y: number) => set(i, ((bottom - y) / height) * scale);
    track.setPointerCapture?.(e.pointerId);
    at(e.clientY);
    (track.querySelector(".week-bar") as HTMLElement | null)?.focus({ preventScroll: true });
    track.onpointermove = (ev) => at(ev.clientY);
    track.onpointerup = () => {
      track.onpointermove = null;
      track.onpointerup = null;
    };
  };

  const keys = (i: number) => (e: KeyboardEvent) => {
    const by: Record<string, number> = { ArrowUp: STEP, ArrowRight: STEP, ArrowDown: -STEP, ArrowLeft: -STEP, PageUp: 60, PageDown: -60 };
    if (e.key in by) set(i, value[i]! + by[e.key]!);
    else if (e.key === "Home") set(i, 0);
    else if (e.key === "End") set(i, max);
    else return;
    e.preventDefault();
  };

  const total = value.reduce((a, b) => a + b, 0);
  return (
    <div className="week-minutes">
      <div className="week-chart">
        {WEEK_DAYS.map((name, i) => (
          <div key={name} className={i === day ? "week-col on" : "week-col"}>
            {/* The whole column takes the pointer: press anywhere in it and drag. */}
            <span className="week-track" onPointerDown={drag(i)}>
              <span className="week-v" aria-hidden="true">
                {minutesWords(value[i]!)}
              </span>
              <span
                className={i > 4 ? "week-bar weekend" : "week-bar"}
                role="slider"
                tabIndex={0}
                aria-label={name}
                aria-valuemin={0}
                aria-valuemax={max}
                aria-valuenow={value[i]}
                aria-valuetext={minutesWords(value[i]!)}
                style={{ height: `max(4px, calc((100% - 22px) * ${value[i]! / top}))` }}
                onKeyDown={keys(i)}
                onFocus={() => setDay(i)}
              />
            </span>
            <span className="week-d" aria-hidden="true">
              {name.slice(0, 2)}
            </span>
          </div>
        ))}
      </div>
      <div className="week-day">
        <b>{WEEK_DAYS[day]}</b>
        <span className="stepper">
          <button type="button" aria-label={`Fewer minutes on ${WEEK_DAYS[day]}`} onClick={() => set(day, value[day]! - STEP)} disabled={value[day] === 0}>
            −
          </button>
          <output aria-live="polite">{value[day]} min</output>
          <button type="button" aria-label={`More minutes on ${WEEK_DAYS[day]}`} onClick={() => set(day, value[day]! + STEP)} disabled={value[day]! >= max}>
            +
          </button>
        </span>
      </div>
      <p className="hint">
        Drag a bar, or pick a day and use − and + (steps of 15 minutes, up to 6 hours). This week: {minutesWords(total)}.
      </p>
    </div>
  );
}
