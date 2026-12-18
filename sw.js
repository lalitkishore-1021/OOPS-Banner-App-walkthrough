// Change this version number every time you want to force phones to update!
const CACHE_NAME = 'srm-hub-v164-bandwidth-saver';

const ASSETS_TO_CACHE = [
    '/',
    '/index.html',
    '/manifest.json',
    '/images/app-icon.svg',
    '/images/themes/gta6-logo.svg',
    '/images/themes/nothing-logo.svg',
    '/images/themes/shubh-logo.svg',
    '/images/themes/shubh-cover.jpg',
    '/images/themes/stage.png',
    '/audio/srm-notification.wav',
    '/audio/gta5-intro.wav'
];

function broadcastSoundToClients() {
    try {
        self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clients) => {
            if (clients && clients.length) {
                clients.forEach((client) => {
                    client.postMessage({ type: 'PLAY_NOTIFICATION_SOUND' });
                });
            }
        }).catch(() => {});
    } catch(e) {}
}

// 1. INSTALL EVENT: Cache the core files and force the update immediately
self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) => {
            console.log('Opened cache');
            return cache.addAll(ASSETS_TO_CACHE);
        })
    );
    // Force the waiting service worker to become active immediately
    self.skipWaiting(); 
});

// 2. ACTIVATE EVENT: Destroy old caches so your phone doesn't get stuck on old code
self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((cacheNames) => {
            return Promise.all(
                cacheNames.map((cacheName) => {
                    if (cacheName !== CACHE_NAME) {
                        console.log('Clearing old cache:', cacheName);
                        return caches.delete(cacheName);
                    }
                })
            );
        })
    );
    // Take control of the page immediately without requiring a refresh
    self.clients.claim(); 
});

// 3. FETCH EVENT: Network First (Ensures you always get the latest code)
self.addEventListener('fetch', (event) => {
    const url = new URL(event.request.url);

    // CRITICAL BYPASS: Never intercept API requests, service worker updates, media streams, Range requests, or CDN audio/video
    // Bypassing event.respondWith allows browser native network stack to handle 206 Partial Content streams,
    // which prevents audio freezing when the screen is locked/turned off in Brave, Chrome, and PWA mode.
    if (
        url.pathname.startsWith('/api/') ||
        url.pathname.startsWith('/music-app') ||
        url.pathname === '/sw.js' ||
        url.pathname.endsWith('/sw.js') ||
        event.request.headers.has('range') ||
        event.request.destination === 'audio' ||
        event.request.destination === 'video' ||
        url.pathname.match(/\.(mp3|wav|ogg|m4a|aac|flac|mp4|webm)$/i) ||
        url.hostname.includes('supabase.co') ||
        url.hostname.includes('googlevideo.com') ||
        url.hostname.includes('youtube.com')
    ) {
        return; 
    }

    // Static immutable assets: Cache-First so repeat opens use 0 bytes from Render
    const isImmutableStatic =
        url.pathname.startsWith('/images/') ||
        url.pathname.startsWith('/music-app/assets/') ||
        url.pathname.startsWith('/music-app/models/') ||
        url.pathname.match(/\.(png|jpg|jpeg|webp|svg|woff2|onnx|wasm)$/i);

    if (isImmutableStatic && event.request.method === 'GET') {
        event.respondWith(
            caches.match(event.request).then((cached) => {
                if (cached) return cached;
                return fetch(event.request).then((networkResponse) => {
                    if (networkResponse && networkResponse.status === 200 && networkResponse.type === 'basic') {
                        const clone = networkResponse.clone();
                        caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
                    }
                    return networkResponse;
                });
            })
        );
        return;
    }

    event.respondWith(
        fetch(event.request).then((networkResponse) => {
            if (networkResponse && networkResponse.status === 200 && networkResponse.type === 'basic') {
                const responseToCache = networkResponse.clone();
                caches.open(CACHE_NAME).then((cache) => {
                    cache.put(event.request, responseToCache);
                });
            }
            return networkResponse;
        }).catch(() => {
            // Network failed, fallback to cache
            return caches.match(event.request);
        })
    );
});

// 4. MESSAGE EVENT: Catch the signals from index.html and show the Mobile Notifications!
self.addEventListener('message', (event) => {
    if (!event.data) return;

    if (event.data.type === 'SHOW_NOTIFICATION') {
        const title = event.data.title;
        const options = {
            body: event.data.body,
            icon: '/images/app-icon.svg',
            badge: '/images/app-icon.svg',
            sound: '/audio/srm-notification.wav',
            silent: false,
            vibrate: [120, 80, 120, 80, 240],
            requireInteraction: false,
            data: { url: event.data.url || '/' }
        };
        self.registration.showNotification(title, options);
        broadcastSoundToClients();
    } else if (event.data.type === 'SCHEDULE_DELAYED_NOTIFICATION') {
        const delay = event.data.delayMs || 30000;
        const title = event.data.title || 'SRM Student Hub';
        const body = event.data.body || 'Background notifications active. You will receive timetable and mess reminders without opening the app.';
        const url = event.data.url || '/';
        const p = new Promise(resolve => {
            setTimeout(() => {
                self.registration.showNotification(title, {
                    body: body,
                    icon: '/images/app-icon.svg',
                    badge: '/images/app-icon.svg',
                    sound: '/audio/srm-notification.wav',
                    silent: false,
                    tag: 'srm-bg-test-' + Date.now(),
                    renotify: true,
                    vibrate: [120, 80, 120, 80, 240],
                    data: { url: url }
                }).then(resolve).catch(resolve);
                broadcastSoundToClients();
            }, delay);
        });
        if (event.waitUntil) {
            event.waitUntil(p);
        }
    } else if (event.data.type === 'UPDATE_SCHEDULE_CACHE') {
        caches.open('srm-offline-data').then(cache => {
            const dataToStore = {
                timetable: event.data.timetable || {},
                attendance: event.data.attendance || [],
                profile: event.data.profile || {},
                updatedAt: Date.now()
            };
            const response = new Response(JSON.stringify(dataToStore), {
                headers: { 'Content-Type': 'application/json' }
            });
            cache.put('/offline-schedule-data.json', response);
        }).catch(err => console.warn('Cache schedule err:', err));
    }
});

// 5. NATIVE PUSH EVENT: Wakes up the Service Worker in the background even when app is closed!
self.addEventListener('push', (event) => {
    let data = {};
    if (event.data) {
        try {
            data = event.data.json();
        } catch(e) {
            data = { title: 'SRM Student Hub', body: event.data.text() };
        }
    } else {
        data = { title: 'SRM Student Hub', body: 'You have a new campus update.' };
    }

    const title = data.title || 'SRM Student Hub';
    const options = {
        body: data.body || 'New notification received.',
        icon: data.icon || '/images/app-icon.svg',
        badge: '/images/app-icon.svg',
        sound: data.sound || '/audio/srm-notification.wav',
        silent: false,
        vibrate: [120, 80, 120, 80, 240],
        tag: data.tag || 'srm-push-' + Date.now(),
        renotify: true,
        data: { url: data.url || '/' }
    };

    broadcastSoundToClients();
    event.waitUntil(self.registration.showNotification(title, options));
});

// 6. NOTIFICATION CLICK: Focus or open the app on click
self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    const targetUrl = (event.notification.data && event.notification.data.url) || '/';
    
    event.waitUntil(
        clients.matchAll({ type: 'window', includeUncontrolled: true }).then((windowClients) => {
            for (let client of windowClients) {
                if (client.url.includes(self.location.origin) && 'focus' in client) {
                    return client.focus();
                }
            }
            if (clients.openWindow) {
                return clients.openWindow(targetUrl);
            }
        })
    );
});

// 7. PERIODIC SYNC: Offline Background Notifications without opening the app!
self.addEventListener('periodicsync', (event) => {
    if (event.tag === 'check-notifications') {
        event.waitUntil(checkAndTriggerBackgroundNotifications());
    }
});

async function checkAndTriggerBackgroundNotifications() {
    // This runs strictly in the background via Service Worker even when the app is completely closed!
    const now = new Date();
    const hours = now.getHours();
    const minutes = now.getMinutes();
    const timeFloat = hours + (minutes / 60);

    // Class timetable notifications removed per user request

    // 1. Mess timings notification
    if (timeFloat >= 7.3 && timeFloat < 7.7) {
        self.registration.showNotification("Breakfast Time - SRM Mess", {
            body: "Breakfast is being served right now in the mess.",
            icon: '/images/app-icon.svg',
            badge: '/images/app-icon.svg',
            sound: '/audio/srm-notification.wav',
            silent: false,
            vibrate: [120, 80, 120, 80, 240],
            tag: 'mess-breakfast',
            data: { url: '/#mess-view' }
        });
        broadcastSoundToClients();
    } else if (timeFloat >= 12.3 && timeFloat < 12.8) {
        self.registration.showNotification("Lunch Time - SRM Mess", {
            body: "Lunch is being served right now in the hostel mess.",
            icon: '/images/app-icon.svg',
            badge: '/images/app-icon.svg',
            sound: '/audio/srm-notification.wav',
            silent: false,
            vibrate: [120, 80, 120, 80, 240],
            tag: 'mess-lunch',
            data: { url: '/#mess-view' }
        });
        broadcastSoundToClients();
    } else if (timeFloat >= 19.3 && timeFloat < 19.8) {
        self.registration.showNotification("Dinner Time - SRM Mess", {
            body: "Dinner is now being served in the hostel mess.",
            icon: '/images/app-icon.svg',
            badge: '/images/app-icon.svg',
            sound: '/audio/srm-notification.wav',
            silent: false,
            vibrate: [120, 80, 120, 80, 240],
            tag: 'mess-dinner',
            data: { url: '/#mess-view' }
        });
        broadcastSoundToClients();
    }
}
