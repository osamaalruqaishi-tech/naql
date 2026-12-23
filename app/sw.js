// يخلي التطبيق يفتح بسرعة، وحتى لو النت مقطوع.
// ما يخزّن ملفاتك ولا قائمتها: هذي دايمًا تنجاب من الإنترنت.
const CACHE = "naql-app-1";
const SHELL = ["./", "manifest.webmanifest", "icon-192.png", "apple-touch-icon.png"];
const LIBS = "https://cdnjs.cloudflare.com/";

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(ks => Promise.all(ks.filter(k => k.startsWith("naql-app-") && k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const r = e.request;
  if (r.method !== "GET") return;
  const root = new URL("./", self.location).href;
  const url = r.url.split("#")[0].split("?")[0];
  // الصفحة نفسها: الأحدث من النت أول، ولو ما في نت نفتح المحفوظة
  if (url === root) {
    e.respondWith(fetch(r).then(res => {
      if (res.ok) { const copy = res.clone(); e.waitUntil(caches.open(CACHE).then(c => c.put("./", copy))); }
      return res;
    }).catch(() => caches.match("./")));
    return;
  }
  const inShell = SHELL.slice(1).some(p => url === root + p);
  if (inShell || r.url.startsWith(LIBS)) {
    e.respondWith(caches.match(r).then(hit => hit || fetch(r).then(res => {
      if (res.ok) { const copy = res.clone(); e.waitUntil(caches.open(CACHE).then(c => c.put(r, copy))); }
      return res;
    })));
  }
});
