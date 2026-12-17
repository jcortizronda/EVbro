// EVbro Service Worker (its version is the asset map the server writes in it below)
// The server writes here the hash of every script and sheet (main.py, `ASSET_HASHES`): the same `?v=` the page asks for, one per
// file. A deploy changes the map, so the browser installs this worker again; what did not change stays in the cache under the same
// name and is not downloaded again (performance audit of 27-11-2026, A1). `VERSION` names the build, for the logs.
const VERSION = '__ASSET_VERSION__';
const ASSET_MAP = __ASSET_MAP__;
const CAR_VERSION = '__CAR_VERSION__';        // the car's pictures and layouts: one hash for the whole folder (main.py)
const CACHE_NAME = 'evbro-static-v2';
// Last good copy of the API reads that paint the app, served with `X-EVbro-Offline` when there is no network (core/offline.js)
const API_CACHE = 'evbro-api-v1';
const OFFLINE_API = [/^\/api\/auth\/status$/, /^\/api\/account\/status$/, /^\/api\/vehicles(\/|$)/, /^\/api\/geofences(\/|$)/, /^\/api\/commands\/catalog$/, /^\/api\/version$/];
// Never kept for offline use: what the offline screens do not paint and is worth more to whoever finds the phone (the Traccar link,
// documents and invoices, the car book, who has access) — security audit of 27-11-2026, B8
const OFFLINE_SKIP = /\/(traccar|documents|invoice|book|access|members|photo)(\/|$)/;
const OFFLINE_MAX_AGE_MS = 7 * 24 * 3600 * 1000;        // an older copy is not served (nor kept)
// Every script and sheet comes from the server's map (ASSET_MAP, main.py `_asset_files`): a new file is precached without being
// listed here (structure audit of 27-11-2026, M6). Only what the map does not cover is listed: the page, the manifest, icons and images.
const STATIC_ASSETS = [...new Set([
  '/',
  '/manifest.json',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/shortcut-lock.png',
  '/static/icons/shortcut-climate.png',
  '/static/icons/shortcut-energy.png',
  '/static/icons/shortcut-trips.png',
  '/static/icons/favicon.svg',
  '/static/icons/ebro-logo.png',
  '/static/vendor/leaflet/images/marker-icon.png',
  '/static/vendor/leaflet/images/marker-icon-2x.png',
  '/static/vendor/leaflet/images/marker-shadow.png',
  ...Object.keys(ASSET_MAP),
])];

// Scripts and sheets go with `?v=`, exactly as the page asks for them: precached without it, they were 1 MB nobody ever used.
function versioned(path) {
  return ASSET_MAP[path] ? path + '?v=' + ASSET_MAP[path] : path;
}

/** Whether a request is a script or sheet of THIS build (its `v` is the hash of the file as it is now). */
function isCurrentAsset(url) {
  if (url.origin !== self.location.origin) return false;
  if (url.pathname.startsWith('/static/car/')) return !!CAR_VERSION && url.searchParams.get('v') === CAR_VERSION;
  return ASSET_MAP[url.pathname] !== undefined && url.searchParams.get('v') === ASSET_MAP[url.pathname];
}

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then(async (cache) => {
      // only what is not there yet under its current name: an unchanged file is not fetched again
      const missing = [];
      for (const url of STATIC_ASSETS.map(versioned)) { if (!(await cache.match(url))) missing.push(url); }
      return cache.addAll(missing).catch((err) => console.warn('[SW] Pre-cache warning:', err));
    })
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys.map((key) => {
          if (key !== CACHE_NAME && key !== API_CACHE) {
            console.log('[SW] Removing old cache', key);
            return caches.delete(key);
          }
        })
      );
    }).then(pruneOldAssets).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  // Other origins (map tiles…): the browser alone; their opaque answers cannot be cached here anyway (performance audit A8)
  if (url.origin !== self.location.origin) return;

  // API reads that paint the app: network first; without network, the last good copy marked as offline.
  if (url.pathname.startsWith('/api')) {
    if (event.request.method === 'GET' && url.origin === self.location.origin && OFFLINE_API.some((re) => re.test(url.pathname))
        && !OFFLINE_SKIP.test(url.pathname)) {
      event.respondWith(apiNetworkFirst(event.request));
    }
    return;                                            // everything else of the API: network only
  }
  // WebSockets and the service worker itself: network only
  if (url.pathname.startsWith('/ws') || url.pathname === '/sw.js') {
    return;
  }

  // Our scripts and sheets of this version never change under that name: from the cache, and from the network only once.
  if (isCurrentAsset(url)) {
    event.respondWith(cacheFirst(event.request));
    return;
  }

  // The rest (the page, pictures, map tiles): network first, so a change shows at once; the cache only without network
  event.respondWith(
    fetch(event.request)
      .then((networkResponse) => {
        if (networkResponse && networkResponse.status === 200 && networkResponse.type === 'basic') {
          const responseToCache = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(event.request, responseToCache);
          });
        }
        return networkResponse;
      })
      // Offline: a shortcut opens «/?go=…»; the page cached as «/» serves it (the query is read by the app, not the server)
      .catch(() => caches.match(event.request, event.request.mode === 'navigate' ? { ignoreSearch: true } : undefined))
  );
});

/** Drops the copies of scripts and sheets whose `v` is no longer the file's (they changed in this deploy, or are gone). */
async function pruneOldAssets() {
  try {
    const cache = await caches.open(CACHE_NAME);
    for (const req of await cache.keys()) {
      const url = new URL(req.url);
      if (url.searchParams.has('v') && !isCurrentAsset(url)) await cache.delete(req);
    }
  } catch (e) { /* the next activation tries again */ }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  if (cached) return cached;
  const fresh = await fetch(request);
  if (fresh && fresh.status === 200 && fresh.type === 'basic') cache.put(request, fresh.clone()).catch(() => {});
  return fresh;
}

/** Drops every offline copy of a car the server no longer shows to this account (a 404: deleted, or no longer shared). */
async function forgetCar(vin) {
  try {
    const cache = await caches.open(API_CACHE);
    const prefix = `/api/vehicles/${vin}`;
    for (const req of await cache.keys()) {
      const path = new URL(req.url).pathname;
      if (path === prefix || path.startsWith(prefix + '/')) await cache.delete(req);
    }
  } catch (e) { /* nothing kept */ }
}

async function apiNetworkFirst(request) {
  try {
    const fresh = await fetch(request);
    if (fresh && fresh.status === 200) {
      const copy = fresh.clone();
      caches.open(API_CACHE).then((cache) => cache.put(request, copy)).catch(() => {});
    } else if (fresh && fresh.status === 404) {
      const car = /^\/api\/vehicles\/([^/]+)/.exec(new URL(request.url).pathname);
      if (car) forgetCar(car[1]);
    }
    return fresh;
  } catch (err) {
    const cached = await caches.match(request, { cacheName: API_CACHE });
    if (!cached) throw err;
    const stamp = Date.parse(cached.headers.get('Date') || '');
    if (!stamp || Date.now() - stamp > OFFLINE_MAX_AGE_MS) {
      caches.open(API_CACHE).then((cache) => cache.delete(request)).catch(() => {});
      throw err;
    }
    const headers = new Headers(cached.headers);
    headers.set('X-EVbro-Offline', cached.headers.get('Date') || new Date().toISOString());
    return new Response(await cached.blob(), { status: 200, statusText: 'OK (offline)', headers });
  }
}

// ---- Web Push (on Android, Chrome delivers it through Google FCM) ----
self.addEventListener('push', (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data && event.data.text() }; }
  event.waitUntil(showPush(data));
});

async function showPush(data) {
  const options = {
    body: data.body || '',
    icon: '/static/icons/icon-192.png',
    badge: '/static/icons/icon-192.png',
    tag: data.tag || data.category || 'evbro',   // the same tag replaces the previous alert instead of stacking them
    // the charge's progress refreshes the same notice without a sound (services/notification_service.py, notify_charge_progress)
    renotify: !data.silent,
    silent: !!data.silent,
    data: { url: data.url || '/' },
  };
  if (typeof data.progress === 'number') {
    // The charge's progress the way a system notice shows one: a thin bar of characters in the text and the battery as a ring in
    // the small picture on the right. The big picture of 05-12-2026 looked thick and foreign (the owner, 06-12-2026)
    options.body = `${chargeTextBar(data.progress)}  ${options.body}`;
    try { options.icon = (await chargeRing(data.progress, data.target, data.done)) || options.icon; } catch (e) { /* the app's icon */ }
  }
  return self.registration.showNotification(data.title || 'EVbro', options);
}

/** «▰▰▰▰▰▰▱▱▱▱»: the battery in ten steps, in the notice's own font. A web notice has no progress bar of its own. */
function chargeTextBar(pct) {
  const filled = Math.max(0, Math.min(10, Math.round(pct / 10)));
  return '▰'.repeat(filled) + '▱'.repeat(10 - filled);
}

/** The notice's picture while charging (a PNG in a data: URL, the small one on the right on Android): a dark disc with the battery
 *  as a ring, blue while charging and green when it ended, the target as a white notch when it is below 100 %, and the figure in
 *  the middle. The disc keeps it readable on a light or a dark shade. Without OffscreenCanvas: the app's icon, the text says it. */
async function chargeRing(pct, target, done) {
  if (typeof OffscreenCanvas === 'undefined') return undefined;
  const S = 192, c = S / 2, r = 74, line = 16;
  const canvas = new OffscreenCanvas(S, S);
  const g = canvas.getContext('2d');
  const value = Math.max(0, Math.min(100, pct));
  const goal = typeof target === 'number' && target > 0 && target < 100 ? target : null;
  const angle = (p) => -Math.PI / 2 + (2 * Math.PI * p) / 100;
  g.fillStyle = '#161618';                                    // the dark card of the app
  g.beginPath(); g.arc(c, c, S / 2, 0, 2 * Math.PI); g.fill();
  g.lineWidth = line;
  g.strokeStyle = '#3a3a3e';                                  // the empty track
  g.beginPath(); g.arc(c, c, r, 0, 2 * Math.PI); g.stroke();
  if (value > 0) {
    g.strokeStyle = done ? '#30d158' : '#2997ff';             // green when it ended, the app's blue while charging
    g.lineCap = 'round';
    g.beginPath(); g.arc(c, c, r, angle(0), angle(value)); g.stroke();
  }
  if (goal !== null) {                                        // the target, a white notch across the ring
    const a = angle(goal);
    g.strokeStyle = '#ffffff'; g.lineWidth = 5; g.lineCap = 'butt';
    g.beginPath(); g.moveTo(c + (r - 13) * Math.cos(a), c + (r - 13) * Math.sin(a)); g.lineTo(c + (r + 13) * Math.cos(a), c + (r + 13) * Math.sin(a)); g.stroke();
  }
  g.fillStyle = '#ffffff';
  g.font = `800 ${value >= 100 ? 34 : 42}px system-ui, sans-serif`;
  g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText(`${Math.round(value)}%`, c, c + 2);
  const blob = await canvas.convertToBlob({ type: 'image/png' });
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return `data:image/png;base64,${btoa(bin)}`;
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || '/';
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((wins) => {
      for (const w of wins) {
        if ('focus' in w) return w.focus();
      }
      return self.clients.openWindow(target);
    })
  );
});
