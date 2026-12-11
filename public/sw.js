// Service worker: makes SonicShare work offline after the first visit.
// Strategy: answer from the cache immediately, refresh the cache in the
// background, so a new deployment is picked up on the next visit.
const CACHE = "sonicshare-v1";
const ASSETS = [
  "./", "./index.html", "./app.css", "./app.js", "./mic-worklet.js", "./favicon.svg",
  "./manifest.webmanifest", "./icons/icon-192.png", "./icons/icon-512.png",
  "./modem/audio.js", "./modem/config.js", "./modem/dsp.js", "./modem/modem.js",
  "./modem/packet.js", "./modem/receiver.js", "./modem/transport.js",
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

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) return;
  event.respondWith(
    caches.open(CACHE).then(async (cache) => {
      const cached = await cache.match(request, { ignoreSearch: true });
      const refresh = fetch(request)
        .then((response) => { if (response.ok) cache.put(request, response.clone()); return response; })
        .catch(() => null);
      if (cached) { event.waitUntil(refresh); return cached; }
      return (await refresh) || (request.mode === "navigate" ? cache.match("./index.html") : Response.error());
    }),
  );
});
