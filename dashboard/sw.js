// Keeps the empty shell of the panel (page, style, scripts, icons) so that it opens fast and says so when there is no connection.
// Answers of the database, sessions and CV links go to another address and are never touched here.
const CACHE = "aky-panel-__BUILD__";
const SHELL = __FILES__;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL.map((f) => new Request(f, { cache: "reload" })))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((all) => Promise.all(all.filter((k) => k.startsWith("aky-panel-") && k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  const name = url.pathname.slice(new URL(registration.scope).pathname.length) || "./";
  if (!SHELL.includes(name)) return;
  // Network first: a new release is used at once, the copy only stands in when there is no connection.
  e.respondWith(fetch(e.request).catch(() => caches.match(name, { cacheName: CACHE })).then((r) => r || Response.error()));
});
