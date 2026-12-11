// Service worker: makes SonicShare work offline after the first visit.
// Strategy: fetch from the network when online (and update the cache), fall
// back to the cache when offline.
const CACHE = "sonicshare-v2";
const ASSETS = [
  "./", "./index.html", "./app.css", "./app.js", "./mic-worklet.js", "./favicon.svg",
  "./manifest.webmanifest", "./icons/icon-192.png", "./icons/icon-512.png",
  "./modem/audio.js", "./modem/config.js", "./modem/dsp.js", "./modem/modem.js",
  "./modem/packet.js", "./modem/receiver.js", "./modem/transport.js", "./modem/fec.js",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

// Network first, cache as fallback: both phones must run the same version of the
// sound protocol, so an online phone always gets the current files; offline, the
// cached copy still works.
self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) return;
  event.respondWith(
    caches.open(CACHE).then(async (cache) => {
      try {
        const response = await fetch(request, { cache: "no-cache" });
        if (response.ok) cache.put(request, response.clone());
        return response;
      } catch {
        const cached = await cache.match(request, { ignoreSearch: true });
        return cached || (request.mode === "navigate" ? cache.match("./index.html") : Response.error());
      }
    }),
  );
});
