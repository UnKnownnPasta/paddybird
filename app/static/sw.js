// Network first, saved copy when offline, so the page opens without a signal. A new field still needs one.
const CACHE = "paddybird-11";
addEventListener("install", () => skipWaiting());
addEventListener("activate", (e) => e.waitUntil(caches.keys()
  .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  // the page loaded before this worker existed, so save what it needs now
  .then(() => caches.open(CACHE))
  .then((c) => c.addAll(["/", "/style.css", "/app.js", "/vendor/leaflet.js", "/vendor/leaflet.css", "/manifest.webmanifest", "/icon-192.png"]))
  .then(() => clients.claim())));
addEventListener("fetch", (e) => {
  const url = new URL(e.request.url), path = url.pathname;
  if (e.request.method !== "GET" || url.origin !== location.origin || path.startsWith("/api/")) return;
  e.respondWith(caches.open(CACHE).then(async (cache) => {
    try {
      const fresh = await fetch(e.request);
      if (fresh.ok) await cache.put(path, fresh.clone());
      return fresh;
    } catch (error) {
      const saved = await cache.match(path);
      if (!saved) throw error;
      return saved;
    }
  }));
});
