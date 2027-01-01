/**
 * Same-origin client for the RecallSpring API. The session cookie is HttpOnly; writes echo the readable
 * `rs_csrf` cookie in `X-CSRF-Token` (double submit) and carry a fresh `Idempotency-Key`.
 */

export const API = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown> | undefined;
  readonly requestId: string | undefined;

  constructor(status: number, code: string, message: string, details?: Record<string, unknown>, requestId?: string) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

function csrfToken(): string {
  const match = document.cookie.split("; ").find((c) => c.startsWith("rs_csrf="));
  return match ? decodeURIComponent(match.slice("rs_csrf=".length)) : "";
}

export function newKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6]! & 0x0f) | 0x40;
  b[8] = (b[8]! & 0x3f) | 0x80;
  const h = Array.from(b, (x: number) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/**
 * Whether React Query fetches a read again (ADR-016 §7, 2026-12-07): over the learner's per-minute limit (429) up to
 * three times after the wait the server names; other client errors never; server errors twice.
 */
export function retryRead(count: number, error: unknown): boolean {
  if (error instanceof ApiError && error.status === 429) return count < 3;
  return !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2;
}

export function retryDelay(count: number, error: unknown): number {
  if (error instanceof ApiError && error.status === 429) {
    const wait = Number(error.details?.retry_after);
    return (Number.isFinite(wait) && wait > 0 ? Math.min(wait, 60) : 5) * 1000;
  }
  return Math.min(1000 * 2 ** count, 30_000);
}

/** Nothing answered. On one's own computer that is RecallSpring itself; elsewhere the connection or the server. */
export function notReached(host = window.location.hostname): ApiError {
  const here = host === "localhost" || host === "127.0.0.1" || host === "[::1]";
  return new ApiError(
    0,
    "offline",
    here
      ? "RecallSpring is not reachable. Check that it is running on this computer."
      : "RecallSpring cannot be reached. Check your internet connection; if other pages open, try again in a few minutes.",
  );
}

const UNAVAILABLE = "RecallSpring is not available right now. The problem is on the server's side, not with your device. Try again in a few minutes.";

let onUnauthenticated: (() => void) | null = null;

export function setUnauthenticatedHandler(fn: () => void): void {
  onUnauthenticated = fn;
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  json?: unknown;
  form?: FormData;
  key?: string;
  params?: Record<string, string | number | undefined | null>;
  /** Finish the request even when the page is closing (a last draft save). */
  keepalive?: boolean;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const method = opts.method ?? (opts.json !== undefined || opts.form ? "POST" : "GET");
  const headers: Record<string, string> = { Accept: "application/json" };
  let body: BodyInit | undefined;
  if (method !== "GET") {
    headers["X-CSRF-Token"] = csrfToken();
    headers["Idempotency-Key"] = opts.key ?? newKey();
  }
  if (opts.form) body = opts.form;
  else if (opts.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.json);
  }
  const query = new URLSearchParams();
  for (const [k, v] of Object.entries(opts.params ?? {})) if (v !== undefined && v !== null) query.set(k, String(v));
  const qs = query.toString();
  let res: Response;
  try {
    res = await fetch(`${API}${path}${qs ? `?${qs}` : ""}`, {
      method,
      headers,
      body,
      credentials: "same-origin",
      ...(opts.keepalive ? { keepalive: true } : {}),
    });
  } catch {
    throw notReached();
  }
  if (res.status === 204) return undefined as T;
  const data: unknown = await res.json().catch(() => null);
  if (!res.ok) throw failure(res, data, path);
  return data as T;
}

function failure(res: Response, data: unknown, path: string): ApiError {
  const e = (data ?? {}) as { code?: string; message?: string; details?: Record<string, unknown>; request_id?: string };
  // Only a missing or expired session signs out; a wrong password or passkey is an ordinary error.
  if (res.status === 401 && e.code === "not_authenticated" && path !== "/auth/login") onUnauthenticated?.();
  // A proxy answered for a server that does not: an error page of its own, not RecallSpring's JSON.
  if (!e.code && res.status >= 502 && res.status <= 504) return new ApiError(res.status, "server_unavailable", UNAVAILABLE);
  return new ApiError(res.status, e.code ?? "error", e.message ?? `Request failed (${res.status}).`, e.details, e.request_id);
}

/** One event of a streamed reply (one JSON object per line). */
export type StreamEvent =
  | { type: "saved"; conversation_id: string }
  | { type: "text"; text: string }
  | { type: "step"; step: unknown }
  | { type: "done"; conversation?: unknown; reply?: unknown }
  | { type: "error"; status: number; code: string; message: string; details?: Record<string, unknown> | null };

/**
 * A write whose answer arrives in pieces: `onEvent` sees each event as it comes; the promise resolves with the final
 * `done` value or rejects with the `error` event (as an ApiError, like any failed request).
 */
export async function streamRequest<T>(path: string, json: unknown, onEvent: (e: StreamEvent) => void, key?: string): Promise<T> {
  const headers = { Accept: "application/x-ndjson", "Content-Type": "application/json", "X-CSRF-Token": csrfToken(), "Idempotency-Key": key ?? newKey() };
  let res: Response;
  try {
    res = await fetch(`${API}${path}`, { method: "POST", headers, body: JSON.stringify(json), credentials: "same-origin" });
  } catch {
    throw notReached();
  }
  if (!res.ok) throw failure(res, await res.json().catch(() => null), path);
  let result: { done: T } | null = null;
  let error: ApiError | null = null;
  const take = (line: string) => {
    if (!line.trim()) return;
    let e: StreamEvent;
    try {
      e = JSON.parse(line) as StreamEvent;
    } catch {
      return;
    }
    if (e.type === "done") result = { done: (e.conversation ?? e.reply) as T };
    else if (e.type === "error") error = new ApiError(e.status, e.code, e.message, e.details ?? undefined);
    onEvent(e);
  };
  try {
    if (res.body) {
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let rest = "";
      for (;;) {
        const { value, done } = await reader.read();
        rest += decoder.decode(value, { stream: !done });
        const lines = rest.split("\n");
        rest = lines.pop() ?? "";
        lines.forEach(take);
        if (done) break;
      }
      take(rest);
    } else {
      (await res.text()).split("\n").forEach(take);
    }
  } catch {
    // the connection broke; what the server finished is still saved
  }
  if (error) throw error;
  if (result) return (result as { done: T }).done;
  throw new ApiError(0, "interrupted", "The connection broke while ChatGPT was answering. Reload the conversation: a finished reply is saved.");
}

/** A search: a read whose words go in the body, because server and proxy logs keep addresses (2027-01-01). */
export const search = <T>(path: string, json: Record<string, unknown>) => request<T>(path, { json });
export const get = <T>(path: string, params?: RequestOptions["params"]) => request<T>(path, { params });
