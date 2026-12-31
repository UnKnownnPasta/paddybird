// Network first, saved copy when offline. Of the API only /api/today is saved; map tiles are left to the browser.
const CACHE = "paddybird-7";
addEventListener("install", () => skipWaiting());
addEventListener("activate", (e) => e.waitUntil(caches.keys()
  .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  // the page loaded before this worker existed, so save what it needs now
  .then(() => fetch("/map.json")).then((r) => r.json())
  .then((m) => caches.open(CACHE).then((c) => c.addAll(["/", "/style.css", "/app.js", "/vendor/leaflet.js", "/vendor/leaflet.css", "/map.json",
    "/manifest.webmanifest", "/icon-192.png", "/api/today", ...Object.keys(m.flood).map((k) => "/flood/" + k + ".png")])))
  .then(() => clients.claim())));
addEventListener("fetch", (e) => {
  const url = new URL(e.request.url), path = url.pathname;
  if (e.request.method !== "GET" || url.origin !== location.origin || (path.startsWith("/api/") && path !== "/api/today")) return;
  e.respondWith(caches.open(CACHE).then(async (cache) => {
    try {
      const fresh = await fetch(e.request);
      if (fresh.ok) await cache.put(path, fresh.clone());
      return fresh;
    } catch (error) {
      const saved = await cache.match(path);
      if (!saved) throw error;
      const headers = new Headers(saved.headers);
      headers.set("x-saved-copy", "1");
      return new Response(saved.body, { status: saved.status, headers });
    }
  }));
});
