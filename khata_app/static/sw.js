// Khata Book Service Worker
// Internet is required for live server enforcement & shutter lock; API calls are never cached.

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate") {
    event.respondWith(
      fetch(event.request).catch(() => {
        const html = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Khata Book — Offline</title>
  <style>
    body { margin:0; font-family: Arial, sans-serif; background:#efe9dc; color:#1e242b; display:flex; align-items:center; justify-content:center; min-height:100vh; padding:16px; }
    .card { background:#fdf9ee; border:1px solid #d7ccb8; border-radius:12px; padding:24px; max-width:380px; width:100%; text-align:center; box-shadow:0 4px 16px rgba(0,0,0,0.1); }
    h1 { color:#b02a37; font-size:1.3rem; margin:0 0 10px; }
    p { font-size:0.98rem; margin:0 0 18px; }
    button { background:#145a32; color:#fff; border:none; border-radius:8px; padding:12px 24px; font-size:1rem; font-weight:700; cursor:pointer; min-height:44px; }
  </style>
</head>
<body>
  <div class="card">
    <h1>No Internet Connection / انٹرنیٹ بند ہے</h1>
    <p>Khata Book requires an active internet connection to sync safely.<br/>کھاتہ بک چلانے کے لیے انٹرنیٹ ضروری ہے۔</p>
    <button onclick="window.location.reload()">Retry / دوبارہ کوشش کریں</button>
  </div>
</body>
</html>`;
        return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8" } });
      })
    );
  }
});
