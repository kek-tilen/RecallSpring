import { useCallback, useRef, useState } from "react";
import { ApiError, get } from "./api";
import { useSetupStatus } from "./pages/Login";

/**
 * The browser check before a public form sends a message (services/browser_check.py, 2026-12-21). The server signs a
 * task in the ALTCHA v2 format; the browser finds the counter whose PBKDF2/SHA-256 key starts with the signed prefix.
 * About a second on a phone, nothing to solve for the person: the page only says that it checks. Web Crypto does the
 * work off the main thread, so the page stays responsive; it exists only on https and 127.0.0.1.
 */

interface Parameters {
  algorithm: string;
  nonce: string;
  salt: string;
  cost: number;
  keyLength: number;
  keyPrefix: string;
}

export interface CheckTask {
  challenge: { parameters: Parameters; signature: string };
  until: number;
}

export type CheckState = "off" | "idle" | "working" | "ready" | "failed" | "unsupported";

const TRIES_AT_ONCE = 8;
const GIVE_UP_MS = 60_000;

export const UNSUPPORTED =
  "This browser cannot finish the check that keeps programs from sending messages through RecallSpring. Use a current browser, or write to the operator.";

export function checkSupported(): boolean {
  return typeof crypto !== "undefined" && !!crypto.subtle && typeof crypto.subtle.deriveBits === "function";
}

function bytes(hex: string): Uint8Array<ArrayBuffer> {
  if (!/^(?:[0-9a-f]{2})*$/i.test(hex)) throw new ApiError(0, "check_failed", "The browser check did not pass. Try again.");
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

function hex(buf: Uint8Array): string {
  return Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function derive(p: Parameters, salt: Uint8Array<ArrayBuffer>, nonce: Uint8Array, counter: number): Promise<Uint8Array> {
  const password = new Uint8Array(nonce.length + 4);
  password.set(nonce);
  new DataView(password.buffer).setUint32(nonce.length, counter); // big-endian, the "uint32" counter of ALTCHA v2
  const key = await crypto.subtle.importKey("raw", password, "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations: p.cost }, key, p.keyLength * 8);
  return new Uint8Array(bits);
}

function startsWith(buf: Uint8Array, prefix: Uint8Array): boolean {
  if (prefix.length > buf.length) return false;
  for (let i = 0; i < prefix.length; i++) if (buf[i] !== prefix[i]) return false;
  return true;
}

/** Find the answer and return what the form sends as `check`: the task and the answer, as base64 JSON. */
export async function solveCheck(task: CheckTask, now: () => number = () => performance.now()): Promise<string> {
  const p = task.challenge.parameters;
  if (p.algorithm !== "PBKDF2/SHA-256") throw new ApiError(0, "check_failed", "The browser check did not pass. Try again.");
  const salt = bytes(p.salt);
  const nonce = bytes(p.nonce);
  const prefix = bytes(p.keyPrefix);
  const start = now();
  for (let first = 0; first <= 0xffffffff; first += TRIES_AT_ONCE) {
    if (now() - start > GIVE_UP_MS) throw new ApiError(0, "check_timeout", "The browser check took too long. Try again.");
    const counters = Array.from({ length: TRIES_AT_ONCE }, (_, i) => first + i);
    const keys = await Promise.all(counters.map((c) => derive(p, salt, nonce, c)));
    const found = keys.findIndex((k) => startsWith(k, prefix));
    if (found >= 0) {
      const solution = { counter: counters[found], derivedKey: hex(keys[found]!), time: Math.round(now() - start) };
      return btoa(JSON.stringify({ challenge: task.challenge, solution }));
    }
  }
  throw new ApiError(0, "check_failed", "The browser check did not pass. Try again.");
}

/**
 * The check of one form. `prepare` starts it when the person starts typing, so it is usually done before they send;
 * `take` waits for it, hands over the answer and forgets it, because each answer works once.
 */
export function useBrowserCheck() {
  const setup = useSetupStatus();
  const needed = setup.data?.check === true;
  const [state, setState] = useState<CheckState>("idle");
  const job = useRef<Promise<string> | null>(null);

  const prepare = useCallback((): Promise<string> | null => {
    if (!needed || !checkSupported()) return null;
    if (job.current) return job.current;
    setState("working");
    const p = get<CheckTask>("/auth/check").then((task) => solveCheck(task));
    job.current = p;
    p.then(
      () => {
        if (job.current === p) setState("ready");
      },
      () => {
        if (job.current !== p) return;
        job.current = null;
        setState("failed");
      },
    );
    return p;
  }, [needed]);

  const take = useCallback(async (): Promise<string | undefined> => {
    if (!needed) return undefined;
    if (!checkSupported()) throw new ApiError(0, "check_unsupported", UNSUPPORTED);
    const p = prepare()!;
    try {
      return await p;
    } finally {
      if (job.current === p) job.current = null;
      setState("idle");
    }
  }, [needed, prepare]);

  /** Send with the answer; when the server says it was not good any more, once more with a new one. */
  const send = useCallback(
    async <T,>(post: (check: string | undefined) => Promise<T>): Promise<T> => {
      try {
        return await post(await take());
      } catch (e) {
        if (!(e instanceof ApiError) || (e.code !== "check_failed" && e.code !== "check_expired")) throw e;
        return post(await take());
      }
    },
    [take],
  );

  const shown: CheckState = !setup.data ? "idle" : !needed ? "off" : !checkSupported() ? "unsupported" : state;
  return { state: shown, prepare, send };
}

export type BrowserCheck = ReturnType<typeof useBrowserCheck>;
