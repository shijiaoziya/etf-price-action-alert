/**
 * sw.js
 * 静态外壳离线 Service Worker：
 * - 对 vendor 静态库做 Cache-First + 后台 SWR 更新
 * - 对其余静态外壳资源做 Network-First（no-cache），断网/异常时回退缓存
 * - ./llms.txt、./data/* 及非静态资源请求全部直通放行
 */
const CACHE_NAME = 'pa-alert-shell-v15';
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
      .then((cache) =>
        Promise.all(
          PRECACHE_URLS.map((u) =>
            fetch(new Request(u, { cache: 'no-cache' })).then((resp) => {
              if (resp && resp.ok) {
                return cache.put(u, resp);
              }
            })
          )
        )
      )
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

  const isVendorLib = url.pathname === getScopePath() + 'vendor/lightweight-charts.standalone.production.js';

  if (isVendorLib) {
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
    return;
  }

  // 其余核心壳文件采用 Network-First（带 no-cache），彻底避免发布后粘旧缓存
  event.respondWith(
    caches.open(CACHE_NAME).then((cache) =>
      fetch(new Request(url.href, { cache: 'no-cache' }))
        .then((resp) => {
          if (resp && resp.ok) {
            if (resp.type === 'basic') {
              cache.put(req, resp.clone()).catch(() => {});
            }
            return resp;
          }
          return cache.match(req, { ignoreSearch: true }).then((cached) => cached || resp);
        })
        .catch(() =>
          cache.match(req, { ignoreSearch: true }).then((cached) => cached || Response.error())
        )
    )
  );
});
