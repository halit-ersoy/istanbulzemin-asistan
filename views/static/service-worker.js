self.addEventListener('activate', event => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.mode !== 'navigate' || new URL(request.url).pathname !== '/') return;
  event.respondWith(fetch(request).catch(() => new Response(
    '<!doctype html><html lang="tr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>İstanbulzemin · Bağlantı</title><body style="margin:10vh auto;padding:24px;max-width:520px;background:#f5f4ef;color:#152e3a;font:17px/1.6 system-ui"><h1>Sunucuya ulaşılamıyor</h1><p>İstanbulzemin sunucusunu başlattıktan sonra arşivi yeniden açabilirsiniz.</p><a href="/">Yeniden dene</a></body></html>',
    {status: 503, headers: {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store'}}
  )));
});
