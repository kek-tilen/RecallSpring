import { useEffect, useState } from "react";

/** The phone layout's breakpoint (styles.css, `max-width: 860px`). */
export const PHONE_QUERY = "(max-width: 860px)";

/**
 * A touch screen without a mouse or trackpad: phones and most tablets (2026-11-29). There the assistants say
 * "Not yet on phone"; a touch laptop with a trackpad keeps the computer behaviour.
 */
export const TOUCH_QUERY = "(hover: none) and (pointer: coarse)";

function matches(query: string): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches;
}

/** True while the media query matches; follows changes. False where matchMedia is missing (tests, old browsers). */
export function useMedia(query: string): boolean {
  const [on, setOn] = useState(() => matches(query));
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(query);
    const change = () => setOn(mq.matches);
    change();
    mq.addEventListener?.("change", change);
    return () => mq.removeEventListener?.("change", change);
  }, [query]);
  return on;
}

/** True on phone-sized screens; follows resizing. */
export function usePhone(): boolean {
  return useMedia(PHONE_QUERY);
}

/** True on a touch screen without a mouse (TOUCH_QUERY). */
export function useTouch(): boolean {
  return useMedia(TOUCH_QUERY);
}

/** The browser's idea of the connection (2026-11-29): false means surely offline; true may still fail. */
export function useOnline(): boolean {
  const [online, setOnline] = useState(() => typeof navigator === "undefined" || navigator.onLine !== false);
  useEffect(() => {
    const on = () => setOnline(true);
    const off = () => setOnline(false);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => {
      window.removeEventListener("online", on);
      window.removeEventListener("offline", off);
    };
  }, []);
  return online;
}
