const CACHE_PREFIX = 'vo-se-app-shell-';
const CACHE_NAME = CACHE_PREFIX + 'v2';
const APP_SHELL = ['/', '/index.html', '/manifest.webmanifest', '/icons/vose-icon.svg'];
const STATIC_FILE = /\.(?:js|mjs|css|wasm|woff2?|svg|png|ico)$/i;

async function precacheBuildAssets(cache) {
  const assets = new Set(['/wasm/vose_core.js', '/wasm/vose_core.wasm']);
  try {
    const response = await fetch('/vose-build-manifest.json', { cache: 'no-store' });
    if (response.ok) {
      const manifest = await response.json();
      for (const entry of Object.values(manifest)) {
        if (!entry || typeof entry !== 'object') continue;
        if (typeof entry.file === 'string') assets.add('/' + (entry.file.startsWith('/') ? entry.file.slice(1) : entry.file));
        for (const group of ['css', 'assets']) {
          if (!Array.isArray(entry[group])) continue;
          for (const file of entry[group]) {
            if (typeof file === 'string') assets.add('/' + (file.startsWith('/') ? file.slice(1) : file));
          }
        }
      }
    }
  } catch {
    // The app shell can still be installed on hosts that do not publish the Vite manifest.
  }

  await Promise.allSettled(Array.from(assets).filter((asset) => STATIC_FILE.test(asset)).map(async (asset) => {
    const assetResponse = await fetch(asset, { cache: 'no-store' });
    if (assetResponse.ok && assetResponse.type === 'basic') {
      await cache.put(asset, assetResponse);
    }
  }));
}

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE_NAME);
    await cache.addAll(APP_SHELL);
    await precacheBuildAssets(cache);
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys
        .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME)
        .map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/auth/')) return;

  if (request.mode === 'navigate') {
    event.respondWith((async () => {
      try {
        const response = await fetch(request);
        if (response && response.ok) {
          const cache = await caches.open(CACHE_NAME);
          await cache.put('/index.html', response.clone());
          await cache.put('/', response.clone());
        }
        return response;
      } catch {
        const cached = await caches.match('/index.html') || await caches.match('/');
        return cached || new Response('VO-SEをオフラインで起動できません。オンラインで一度VO-SEを開いてください。', {
          status: 503,
          headers: { 'Content-Type': 'text/plain; charset=utf-8' },
        });
      }
    })());
    return;
  }

  if (STATIC_FILE.test(url.pathname)) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      const cached = await cache.match(request);
      if (cached) return cached;
      try {
        const response = await fetch(request);
        if (response && response.ok && response.type === 'basic') {
          await cache.put(request, response.clone());
        }
        return response;
      } catch {
        return new Response('このファイルはまだオフライン用キャッシュにありません。', {
          status: 503,
          headers: { 'Content-Type': 'text/plain; charset=utf-8' },
        });
      }
    })());
  }
});
