import { describe, expect, it } from "vitest";
import { ApiError, retryDelay, retryRead } from "./api";
import { waitingText } from "./components/SourceViews";

/** Fair turns and per-learner limits as the learner sees them (ADR-016 §7, 2026-12-07). */

describe("Too many requests", () => {
  const limited = new ApiError(429, "too_many_requests", "Too many requests at once from your account.", { retry_after: 8 });

  it("fetches a read again after the wait the server names, up to three times", () => {
    expect([0, 1, 2, 3].map((n) => retryRead(n, limited))).toEqual([true, true, true, false]);
    expect(retryDelay(0, limited)).toBe(8000);
    expect(retryDelay(0, new ApiError(429, "too_many_requests", "x"))).toBe(5000); // no wait given: five seconds
  });

  it("leaves other answers as before", () => {
    expect(retryRead(0, new ApiError(404, "not_found", "x"))).toBe(false);
    expect([0, 1, 2].map((n) => retryRead(n, new ApiError(503, "drawing_busy", "x")))).toEqual([true, true, false]);
    expect(retryDelay(1, new Error("offline"))).toBe(2000);
  });
});

describe("A file waiting its turn", () => {
  it("counts only the learner's own files ahead", () => {
    expect(waitingText(1)).toMatch(/^Waiting its turn\. 1 of your files is read before it\. /);
    expect(waitingText(3)).toContain("3 of your files are read before it.");
    expect(waitingText(0)).toMatch(/^Waiting its turn\. Each learner's files/);
    expect(waitingText(null)).toContain("this page updates by itself");
  });
});
