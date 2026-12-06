/* Tether service worker: makes the app installable and receives the phone's share menu. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method === "POST" && url.pathname === "/share-target") {
    event.respondWith(stashShare(event.request));
  }
  // Everything else goes straight to the PC (no offline cache: Tether needs the PC anyway).
});

async function stashShare(request) {
  const form = await request.formData();
  const text = [form.get("title"), form.get("text"), form.get("url")].filter(Boolean).join("\n").trim();
  const files = form.getAll("files").filter((f) => f && f.size);
  const cache = await caches.open("tether-share");
  for (let i = 0; i < files.length; i++) {
    await cache.put(`/share/file/${i}`, new Response(files[i], {
      headers: { "Content-Type": files[i].type || "application/octet-stream", "X-Name": encodeURIComponent(files[i].name || `file${i}`) },
    }));
  }
  await cache.put("/share/meta", new Response(JSON.stringify({ text, count: files.length })));
  return Response.redirect("/?share=1", 303);
}
