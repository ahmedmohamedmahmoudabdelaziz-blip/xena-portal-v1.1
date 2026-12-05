// Minimal service worker for the Samurai Portal PWA install prompt.
// No offline caching: the portal is a live-data app, stale caches are worse
// than no cache. Presence of this file stops the 500s on /sw.js.
self.addEventListener('install', (e) => { self.skipWaiting(); });
self.addEventListener('activate', (e) => { e.waitUntil(self.clients.claim()); });
