/* Service worker mínimo de Zumit: lo justo para que el navegador ofrezca instalar la app y una
   pantalla «sin conexión». NO guarda API, datos de negocio ni /zmanager: solo /offline.html. */
const CACHE = 'zumit-offline-v1';
const OFFLINE_URL = '/offline.html';

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.add(OFFLINE_URL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.mode !== 'navigate') return; // todo lo demás va directo a la red
  const path = new URL(req.url).pathname;
  if (path.startsWith('/zmanager')) return;
  event.respondWith(fetch(req).catch(() => caches.match(OFFLINE_URL)));
});
