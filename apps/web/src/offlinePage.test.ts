import { beforeAll, describe, expect, it, vi } from "vitest";

let script = "";
beforeAll(async () => {
  const fsModule = "node:fs"; // read with Node, as in themeContrast.test.ts
  const { readFileSync } = (await import(/* @vite-ignore */ fsModule)) as { readFileSync: (path: string, encoding: string) => string };
  const cwd = (globalThis as unknown as { process: { cwd(): string } }).process.cwd(); // apps/web
  script = readFileSync(`${cwd}/public/sw.js`, "utf8");
});

/** public/sw.js (2026-12-19): which page stands in when RecallSpring cannot be loaded. */
function worker(answer: () => Promise<Response>) {
  const handlers: Record<string, (e: unknown) => void> = {};
  const self = { location: { origin: "https://study.example.org" }, addEventListener: (name: string, fn: (e: unknown) => void) => (handlers[name] = fn) };
  const caches = { match: vi.fn(async () => new Response("kept page")) };
  new Function("self", "caches", "fetch", script)(self, caches, answer);
  return async () => {
    let reply: Promise<Response> | undefined;
    handlers.fetch!({ request: { method: "GET", mode: "navigate", url: "https://study.example.org/review" }, respondWith: (r: Promise<Response>) => (reply = r) });
    return (await reply!).text();
  };
}

describe("when a page cannot be loaded", () => {
  it("shows the proxy's own page when it has one", async () => {
    const open = worker(async () => new Response("proxy page", { status: 503, headers: { "X-RecallSpring-Unavailable": "1" } }));
    expect(await open()).toBe("proxy page");
  });
  it("shows the kept page for a proxy without one, and when nothing answers", async () => {
    expect(await worker(async () => new Response("502 Bad Gateway", { status: 502 }))()).toBe("kept page");
    expect(await worker(async () => Promise.reject(new TypeError("no network")))()).toBe("kept page");
  });
  it("leaves RecallSpring's own pages alone", async () => {
    expect(await worker(async () => new Response("app", { status: 200 }))()).toBe("app");
  });
});
