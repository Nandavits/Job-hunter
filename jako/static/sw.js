// Sahaya's background helper: shows push notifications and opens the right page when you tap one.
// It caches nothing private: the app always loads fresh from the server.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('push', e => {
  let data = {};
  try { data = e.data ? e.data.json() : {}; } catch (_) { data = {body: e.data ? e.data.text() : ''}; }
  e.waitUntil(self.registration.showNotification(data.title || 'Sahaya', {
    body: data.body || '', icon: '/icon-192.png', badge: '/icon-192.png',
    data: {url: data.url || '/'}, tag: data.tag || 'sahaya', renotify: true
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || '/';
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    for (const c of list) { if (c.url.startsWith(self.location.origin) && 'focus' in c) { c.navigate(url); return c.focus(); } }
    return self.clients.openWindow(url);
  }));
});
