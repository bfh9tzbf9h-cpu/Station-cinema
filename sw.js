// Offline helper for the Station Cinema screen. Keeps a copy of the page, the data and the posters.
var V = "sc-v1", POSTERS = "sc-posters-v1";

self.addEventListener("install", function (e) {
  e.waitUntil(caches.open(V).then(function (c) { return c.addAll(["./", "index.html"]).catch(function () {}); }).then(function () { return self.skipWaiting(); }));
});
self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (ks) {
    return Promise.all(ks.filter(function (k) { return k !== V && k !== POSTERS; }).map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});

function networkFirst(req, name, ms) {
  return new Promise(function (resolve) {
    var settled = false;
    function fallback() { return caches.match(req, { ignoreSearch: true }).then(function (r) { return r || Response.error(); }); }
    var t = setTimeout(function () { if (!settled) { settled = true; fallback().then(resolve); } }, ms);
    fetch(req).then(function (r) {
      if (r && r.ok) { var copy = r.clone(); caches.open(name).then(function (c) { c.put(req.url.split("?")[0], copy); }); }
      if (!settled) { settled = true; clearTimeout(t); resolve(r); }
    }).catch(function () { if (!settled) { settled = true; clearTimeout(t); fallback().then(resolve); } });
  });
}
function cacheFirst(req, name) {
  return caches.match(req).then(function (hit) {
    if (hit) return hit;
    return fetch(req).then(function (r) {
      if (r && (r.ok || r.type === "opaque")) { var copy = r.clone(); caches.open(name).then(function (c) { c.put(req, copy); }); }
      return r;
    });
  });
}

self.addEventListener("fetch", function (e) {
  var req = e.request;
  if (req.method !== "GET") return;
  var u = new URL(req.url);
  if (u.hostname.indexOf("open-meteo") !== -1) return;          // weather is handled by the page
  if (u.origin === location.origin) {
    var path = u.pathname;
    if (path.indexOf("/posters/") !== -1) { e.respondWith(cacheFirst(req, POSTERS)); return; }
    if (/(films|settings)\.json$/.test(path) || /\/$|index\.html$/.test(path)) { e.respondWith(networkFirst(req, V, 6000)); return; }
  } else if (/stationcinema\.com/.test(u.hostname) && /\.(png|jpg|jpeg|gif|webp)$/i.test(u.pathname)) {
    e.respondWith(cacheFirst(req, POSTERS).catch(function () { return Response.error(); }));       // rating logos and fallback posters
  }
});

// The page can send a list of posters to keep; everything else is removed so storage never grows.
self.addEventListener("message", function (e) {
  if (!e.data || e.data.type !== "keep-posters") return;
  var keep = e.data.urls || [];
  e.waitUntil(caches.open(POSTERS).then(function (c) {
    return c.keys().then(function (ks) {
      return Promise.all(ks.filter(function (k) {
        return k.url.indexOf("/posters/") !== -1 && !keep.some(function (u) { return k.url.indexOf(u) !== -1; });
      }).map(function (k) { return c.delete(k); }));
    });
  }));
});
