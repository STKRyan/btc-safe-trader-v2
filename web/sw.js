'use strict';

self.addEventListener('install', event => {
  self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('push', event => {
  let note = {};
  try { note = event.data ? event.data.json() : {}; }
  catch (_) { note = { body: event.data ? event.data.text() : '' }; }
  const title = String(note.title || 'JARVIS WIN CONFIRMED').slice(0, 140);
  const body = String(note.body || 'A Jarvis paper position settled as a verified win.').slice(0, 900);
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(clients => {
    // A visible dashboard already renders the premium in-page win toast.
    // Native notifications are reserved for background or closed clients.
    if (clients.some(client => client.visibilityState === 'visible')) return;
    return self.registration.showNotification(title, {
      body,
      icon: '/assets/jarvis-app-icon-180.png',
      badge: '/assets/jarvis-app-icon-180.png',
      tag: String(note.id || ('jarvis-win-' + Date.now())),
      renotify: true,
      requireInteraction: true,
      vibrate: [90, 55, 140, 55, 220],
      data: { url: '/', event_type: 'WIN', asset: String(note.asset || '') }
    });
  }));
});

self.addEventListener('message', event => {
  const data = event.data || {};
  if (data.type !== 'JARVIS_SHOW_NOTIFICATION' || !data.note) return;
  const note = data.note;
  const title = String(note.title || 'JARVIS ALERT').slice(0, 140);
  const details = [
    note.body,
    note.action ? 'ACTION: ' + note.action : '',
    note.entry != null ? 'ENTRY: ' + note.entry : '',
    note.target != null ? 'TARGET: ' + note.target : '',
    note.stop != null ? 'STOP: ' + note.stop : '',
    note.profit_pct != null ? 'EXPECTED GAIN: ' + note.profit_pct + '%' : '',
    note.sell_pct != null ? 'SELL / EXIT: ' + note.sell_pct + '%' : '',
    note.hold_guidance ? 'HOLD: ' + note.hold_guidance : '',
    note.strategy ? 'STRATEGY: ' + note.strategy : '',
    note.timeframe ? 'TIMEFRAME: ' + note.timeframe : ''
  ].filter(Boolean).join(' · ').slice(0, 900);
  event.waitUntil(self.registration.showNotification(title, {
    body: details || 'Open Jarvis Obsidian for the latest market alert.',
    icon: '/assets/jarvis-app-icon-180.png',
    badge: '/assets/jarvis-app-icon-180.png',
    tag: String(note.id || ('jarvis-' + Date.now())),
    renotify: true,
    requireInteraction: note.importance === 'critical' || note.importance === 'high',
    vibrate: note.importance === 'critical' ? [120, 70, 180] : [70, 50, 100],
    data: { url: '/' }
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin).href;
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(clients => {
    for (const client of clients) {
      if (client.url.startsWith(self.location.origin) && 'focus' in client) return client.focus();
    }
    return self.clients.openWindow(target);
  }));
});
