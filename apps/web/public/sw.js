/*
 * RecallSpring's service worker (2026-11-29). It does one thing: when a page cannot be loaded (no connection, or
 * the server is not reachable behind a proxy: 502-504), it shows offline.html instead of the browser's error page.
 * A proxy that has a page of its own for that says so with X-RecallSpring-Unavailable, and that page is shown
 * (infra/proxy, 2026-12-19): it knows that the connection works and the server does not.
 * It never stores the app, the API or any learner data; every request goes to the network first. Answer drafts
 * are kept by the app itself, in this browser's storage.
 */
const CACHE = "rs-offline-v2";
const FILES = ["/offline.html", "/offline.css", "/favicon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(FILES))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((n) => n.startsWith("rs-") && n !== CACHE).map((n) => caches.delete(n))))
      .then(() => self.clients.claim()),
  );
});

const unreachable = (response) =>
  response.status >= 502 && response.status <= 504 && !response.headers.has("X-RecallSpring-Unavailable");

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname === "/mcp" || url.pathname.startsWith("/mcp/")) return;
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then((response) => (unreachable(response) ? caches.match("/offline.html").then((page) => page || response) : response))
        .catch(() => caches.match("/offline.html").then((page) => page || Response.error())),
    );
    return;
  }
  if (FILES.includes(url.pathname)) {
    event.respondWith(fetch(request).catch(() => caches.match(url.pathname).then((hit) => hit || Response.error())));
  }
});
