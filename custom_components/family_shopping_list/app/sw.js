// Keeps a copy of the app's own files, so it opens without a signal.
// It never touches sign-in requests or list data.
const PREFIX = "family-shopping-list-";
const CACHE = `${PREFIX}__VERSION__`;
const BASE = "/family_shopping_list/";
const FILES = [
  "", "app.js", "dom.js", "model.js", "settings.js", "app.css", "manifest.webmanifest",
  "icon-180.png", "icon-192.png", "icon-512.png",
].map((name) => BASE + name);

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(FILES.map((url) => new Request(url, { cache: "reload" }))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        // Home Assistant keeps caches at this address too. Leave those alone.
        Promise.all(keys.filter((k) => k.startsWith(PREFIX) && k !== CACHE).map((k) => caches.delete(k))),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const { method, url } = event.request;
  const { origin, pathname } = new URL(url);
  if (method !== "GET" || origin !== self.location.origin || !FILES.includes(pathname)) return;
  event.respondWith(
    caches
      .open(CACHE)
      .then((cache) => cache.match(pathname))
      .then((hit) => hit || fetch(event.request)),
  );
});
