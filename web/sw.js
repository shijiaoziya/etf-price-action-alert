/**
 * sw.js
 * 静态外壳离线 Service Worker：
 * - 仅对静态外壳资源做 Cache-First + 后台 SWR 更新
 * - ./llms.txt、./data/* 及非静态资源请求全部直通放行
 */
const CACHE_NAME = 'pa-alert-shell-v9';
const PRECACHE_URLS = [
  './',
  './index.html',
  './manifest.webmanifest',
  './icon.svg',
  './styles.css',
  './app.js',
  './cache_worker.js',
  './vendor/lightweight-charts.standalone.production.js',
  './primitives/climax_highlighter.js',
  './primitives/horizontal_zone.js',
  './primitives/trendline_pattern.js',
  './primitives/user_drawings.js',
  './primitives/volume_profile.js',
  './indicators/offline_indicators.js',
];

function getScopePath() {
  try {
    return new URL('./', self.registration.scope).pathname;
  } catch (_) {
    return '/';
  }
}

function isStaticShellAsset(url) {
  if (url.origin !== self.location.origin) return false;
  const scopePath = getScopePath();
  const path = url.pathname;
  if (path.startsWith(scopePath + 'data/') || path === scopePath + 'llms.txt') return false;
  if (path === scopePath || path === scopePath + 'index.html') return true;
  if (path === scopePath + 'manifest.webmanifest' || path === scopePath + 'icon.svg') return true;
  if (path === scopePath + 'styles.css' || path === scopePath + 'app.js' || path === scopePath + 'cache_worker.js') return true;
  if (path === scopePath + 'vendor/lightweight-charts.standalone.production.js') return true;
  if (path === scopePath + 'indicators/offline_indicators.js') return true;
  if (path.startsWith(scopePath + 'primitives/') && path.endsWith('.js')) return true;
  return false;
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(PRECACHE_URLS))
      .then(() => self.skipWaiting())
      .catch(() => {})
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => k !== CACHE_NAME)
            .map((k) => caches.delete(k))
        )
      )
      .then(() => self.clients.claim())
      .catch(() => {})
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  let url;
  try {
    url = new URL(req.url);
  } catch (_) {
    return;
  }

  // ./llms.txt、./data/* 及非静态资源全部直通放行
  if (!isStaticShellAsset(url)) return;

  event.respondWith(
    caches.open(CACHE_NAME).then((cache) =>
      cache.match(req, { ignoreSearch: true }).then((cached) => {
        const networkPromise = fetch(req)
          .then((resp) => {
            if (resp && resp.ok && resp.type === 'basic') {
              cache.put(req, resp.clone()).catch(() => {});
            }
            return resp;
          })
          .catch(() => null);

        if (cached) {
          event.waitUntil(networkPromise);
          return cached;
        }
        return networkPromise.then((resp) => resp || Response.error());
      })
    )
  );
});
