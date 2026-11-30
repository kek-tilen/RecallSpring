import { useEffect, useRef } from "react";

/*
 * The One at a time switch of a simulation (mockups `simulation-views` and `simulation-answering`, 2026-11-29): one
 * setting for answering and for reading a submitted simulation, remembered in this browser, off at first.
 */
const ONE_KEY = "rs.simOneAtATime";

export function readOne(): boolean {
  try {
    return localStorage.getItem(ONE_KEY) === "1";
  } catch {
    return false;
  }
}

export function writeOne(on: boolean): void {
  try {
    if (on) localStorage.setItem(ONE_KEY, "1");
    else localStorage.removeItem(ONE_KEY);
  } catch {
    /* private mode: the switch simply is not remembered */
  }
}

/**
 * One at a time on a computer (2026-11-29): ← and → move between questions, except in a text box (there they move the
 * cursor) and with a modifier (Alt+← is Back). On an option they move on instead of changing the answer; ↑ ↓ keep
 * choosing among the options.
 */
export function useArrowSteps(on: boolean, step: (d: 1 | -1) => void): void {
  const ref = useRef(step);
  ref.current = step;
  useEffect(() => {
    if (!on) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.defaultPrevented) return;
      const t = e.target instanceof HTMLElement ? e.target : null;
      if (t?.closest("textarea, select, [contenteditable='true'], dialog, [role='dialog']")) return;
      if (t instanceof HTMLInputElement && t.type !== "radio" && t.type !== "checkbox") return;
      e.preventDefault(); // a radio would otherwise change the answer
      ref.current(e.key === "ArrowRight" ? 1 : -1);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [on]);
}

/**
 * Keys 1-9 choose an option of a closed question (2026-11-30): never in a text box, a list or a dialog, never with a
 * modifier. `pick` gets the option's index and the element that had the focus; it says whether the key was used.
 */
export function useNumberKeys(on: boolean, pick: (n: number, from: HTMLElement | null) => boolean): void {
  const ref = useRef(pick);
  ref.current = pick;
  useEffect(() => {
    if (!on) return;
    const onKey = (e: KeyboardEvent) => {
      if (!/^[1-9]$/.test(e.key)) return;
      if (e.altKey || e.ctrlKey || e.metaKey || e.defaultPrevented || e.repeat) return;
      const t = e.target instanceof HTMLElement ? e.target : null;
      if (t?.closest("textarea, select, [contenteditable='true'], dialog, [role='dialog']")) return;
      if (t instanceof HTMLInputElement && t.type !== "radio" && t.type !== "checkbox") return;
      if (ref.current(Number(e.key) - 1, t)) e.preventDefault();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [on]);
}

export function OneSwitch({ on, onChange }: { on: boolean; onChange: (on: boolean) => void }) {
  return (
    <label className="row small sim-one-switch">
      <span>One at a time</span>
      <input type="checkbox" role="switch" className="switch" checked={on} onChange={(e) => onChange(e.target.checked)} />
    </label>
  );
}
