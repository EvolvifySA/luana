/* AtraVet — service worker.
 * Páginas: sempre da internet (dados de paciente não ficam guardados no aparelho).
 * Sem internet: mostra a tela "Sem conexão".
 * Arquivos fixos (css, js, ícones, fontes): guardados para abrir mais rápido. */
const VERSAO = 'atravet-v1';
const FIXOS = ['/static/pwa/offline.html', '/static/pwa/icone-192.png', '/static/vendor/bootstrap.min.css',
               '/static/vendor/bootstrap-icons.min.css', '/static/vendor/bootstrap.bundle.min.js'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(VERSAO).then(c => c.addAll(FIXOS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VERSAO).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (req.mode === 'navigate') {
    e.respondWith(fetch(req).catch(() => caches.match('/static/pwa/offline.html')));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    e.respondWith(caches.match(req).then(r => r || fetch(req).then(resp => {
      if (resp.ok) { const copia = resp.clone(); caches.open(VERSAO).then(c => c.put(req, copia)); }
      return resp;
    })));
  }
});
