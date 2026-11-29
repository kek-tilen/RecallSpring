import { useEffect, useState } from "react";

/** The phone layout's breakpoint (styles.css, `max-width: 860px`). */
export const PHONE_QUERY = "(max-width: 860px)";

/**
 * A touch screen without a mouse or trackpad: phones and most tablets (2026-11-29). There the assistants say
 * "Not yet on phone"; a touch laptop with a trackpad keeps the computer behaviour. useTouch also trusts a computer's
 * operating system and the learner's own "On a computer" (2026-11-30).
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

/**
 * The operating system says this is a computer (2026-11-30). Some Windows computers report only a touch screen to
 * the browser, even with a mouse or trackpad, so the media query alone sent them "Not yet on phone". Chromium's
 * client hints name the platform; without them only Windows is trusted from `navigator.platform` (an iPad says
 * "MacIntel" and Android says "Linux").
 */
export function desktopOS(): boolean {
  if (typeof navigator === "undefined") return false;
  const hints = (navigator as Navigator & { userAgentData?: { platform?: string; mobile?: boolean } }).userAgentData;
  if (hints?.platform) return !hints.mobile && ["Windows", "macOS", "Linux", "Chrome OS"].includes(hints.platform);
  return /^Win/.test(navigator.platform ?? "");
}

/** The learner said "On a computer" in this browser: a convenience of this browser only, never sent anywhere. */
export const ON_COMPUTER_STORE = "rs-on-computer";
const ON_COMPUTER_EVENT = "rs-on-computer";

function saidComputer(): boolean {
  try {
    return localStorage.getItem(ON_COMPUTER_STORE) === "1";
  } catch {
    return false;
  }
}

let onComputerNow = false;

export function sayOnComputer(): void {
  try {
    localStorage.setItem(ON_COMPUTER_STORE, "1");
  } catch {
    onComputerNow = true; // private window or blocked storage: it holds until the page is reloaded
  }
  window.dispatchEvent(new Event(ON_COMPUTER_EVENT));
}

/**
 * True on a touch screen without a mouse (TOUCH_QUERY), unless the operating system is a computer's or the learner
 * said they are on a computer.
 */
export function useTouch(): boolean {
  const touch = useMedia(TOUCH_QUERY);
  const [computer, setComputer] = useState(() => onComputerNow || saidComputer());
  useEffect(() => {
    const change = () => setComputer(onComputerNow || saidComputer());
    window.addEventListener(ON_COMPUTER_EVENT, change);
    window.addEventListener("storage", change);
    return () => {
      window.removeEventListener(ON_COMPUTER_EVENT, change);
      window.removeEventListener("storage", change);
    };
  }, []);
  return touch && !computer && !desktopOS();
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
