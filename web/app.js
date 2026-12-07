/* Tether web app: runs on the phone and on the PC (localhost). No build step. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const store = {
  get(k, d = null) { try { const v = localStorage.getItem("tether." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("tether." + k, JSON.stringify(v)); } catch {} },
  del(k) { try { localStorage.removeItem("tether." + k); } catch {} },
};

let token = null;
let ws = null;
let state = null;
let currentRun = null;
let lastSentHash = store.get("lastSentHash");
let loadedVersion = null;     // app version this page was loaded with; a newer server means reload
const ANDROID = !!window.TetherAndroid;     // running inside the Tether phone app
const canClipboard = !!((window.isSecureContext || ANDROID) && navigator.clipboard);
const QS = new URLSearchParams(location.search);
const MINI = QS.get("mini") === "1";   // the small pop-up window opened by the PC shortcut
if (MINI) document.documentElement.classList.add("mini");

/* ------------------------------------------------------------ helpers */
function toast(msg, bad = false) {
  const t = document.createElement("div");
  t.className = "toast" + (bad ? " bad" : "");
  t.textContent = msg;
  $("#toasts").append(t);
  setTimeout(() => t.remove(), bad ? 5000 : 2600);
}

async function api(path, opts = {}) {
  const headers = { "X-Tether-Token": token, ...(opts.headers || {}) };
  let body = opts.body;
  if (body && !(body instanceof FormData) && typeof body !== "string") {
    body = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, { method: opts.method || (body ? "POST" : "GET"), headers, body });
  if (r.status === 401) { unpair(); throw new Error("Not paired"); }
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(data.error || data || r.statusText);
  return data;
}
const post = (path, body = {}) => api(path, { method: "POST", body });
const authed = (path) => path + (path.includes("?") ? "&" : "?") + "t=" + encodeURIComponent(token);

async function guard(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; }
  catch (e) { toast(e.message || String(e), true); }
}

function ago(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + " min ago";
  if (s < 86400) return Math.floor(s / 3600) + " h ago";
  return new Date(ts * 1000).toLocaleDateString();
}
function bytes(n) {
  if (n == null) return "–";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(n < 10 && i ? 1 : 0) + " " + u[i];
}
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) e.append(k.nodeType ? k : String(k));
  return e;
}
async function sha(text) {
  if (!crypto.subtle) return text.length + ":" + text.slice(0, 64);
  const buf = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
}

/* Copy to this device. Falls back to execCommand on plain-http pages. */
async function copyText(text) {
  if (canClipboard) { await navigator.clipboard.writeText(text); return; }
  const ta = el("textarea", { style: "position:fixed;opacity:0" }); ta.value = text;
  document.body.append(ta); ta.select();
  const ok = document.execCommand("copy"); ta.remove();
  if (!ok) throw new Error("Copy blocked by the browser");
}
async function copyImage(url) {
  if (!canClipboard || !window.ClipboardItem) throw new Error("Image copy needs HTTPS (see README: Tailscale). Long-press the image to save it.");
  const item = new ClipboardItem({ "image/png": fetch(url).then(r => r.blob()) });
  await navigator.clipboard.write([item]);
}

/* ------------------------------------------------------------ pairing */
function readHashToken() {
  const m = location.hash.match(/[#&]t=([^&]+)/);
  if (m) {
    store.set("token", decodeURIComponent(m[1]));
    history.replaceState(null, "", location.pathname + location.search);
  }
}
function unpair() {
  store.del("token"); token = null;
  if (ANDROID) { TetherAndroid.unpair(); return; }
  if (ws) ws.close();
  $("#app").classList.add("hidden"); $("#pair").classList.remove("hidden");
}
$("#pairForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const v = $("#pairInput").value.trim();
  const m = v.match(/t=([^&\s]+)/);
  if (!m) return toast("That link has no pairing code (#t=…)", true);
  try {
    const u = new URL(v);
    if (u.origin !== location.origin) { location.href = v; return; }
  } catch {}
  store.set("token", decodeURIComponent(m[1])); start();
});

/* ------------------------------------------------------------ socket */
function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws?t=${encodeURIComponent(token)}`);
  setConn("Connecting…", "");
  ws.onopen = () => setConn(state ? state.host : "Connected", "on");
  ws.onclose = () => {
    setConn("Offline — retrying", "off");
    if (token) setTimeout(connect, 2000);
  };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
}
function send(msg) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg)); }
function setConn(text, cls) { const c = $("#conn"); c.className = "conn " + cls; c.lastElementChild.textContent = text; }

function onMessage(m) {
  switch (m.type) {
    case "state":
      if (loadedVersion && m.state.version !== loadedVersion) { location.reload(); return; }
      state = m.state; loadedVersion = loadedVersion || state.version; setConn(state.host, "on"); renderAll(); break;
    case "update": state.update = m.update; renderUpdate(); break;
    case "restarting": toast("Tether is restarting with the new version…"); break;
    case "toast": toast(m.text); break;
    case "clip":
      state.clips.unshift(m.clip); renderClips(m.clip.id);
      if (m.clip.source === "pc") autoCopy(m.clip);
      break;
    case "clips": state.clips = m.clips; renderClips(); break;
    case "stats": renderStats(m.stats); if (typeof hudStats === "function") hudStats(m.stats); break;
    case "away": state.away = m.on; renderAway(); break;
    case "claude_event":
      state.claude_events.unshift(m.event); renderEvents();
      if (document.hasFocus()) toast(m.event.title);
      else if (window.tetherNotify && m.event.kind !== "decision") tetherNotify(m.event.title, m.event.message);
      break;
    case "claude_pending":
      state.pending.push(m.pending); renderPending(); buzz();
      if (window.tetherNotify && !document.hasFocus()) tetherNotify("Claude needs your OK", m.pending.detail || m.pending.tool || "");
      break;
    case "claude_resolved": state.pending = state.pending.filter(p => p.id !== m.id); renderPending(); break;
    case "run_update": {
      const i = state.runs.findIndex(r => r.id === m.run.id);
      if (i >= 0) state.runs[i] = m.run; else state.runs.unshift(m.run);
      if (currentRun && currentRun.id === m.run.id) { currentRun.run = m.run; renderRun(); }
      break;
    }
    case "run_event":
      if (currentRun && currentRun.id === m.run_id) { currentRun.events.push(m.item); appendRunItem(m.item); }
      break;
    case "files_received": toast(`PC saved ${m.files.length} file(s)`); break;
    case "ring": startRing(); break;
    case "error": toast(m.error, true); break;
    default: if (typeof novaOnMessage === "function") novaOnMessage(m);
  }
}

/* ------------------------------------------------------------ tabs */
function showTab(name) {
  $$(".bottom button").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach(t => t.classList.toggle("hidden", t.id !== "tab-" + name));
  store.set("tab", name);
  if (name === "pc") { refreshScreen(); loadSys(true); loadNet(); }
  if (typeof novaTabShown === "function") novaTabShown(name === "nova");
  window.scrollTo(0, 0);
}
$$(".bottom button").forEach(b => b.addEventListener("click", () => {
  showTab(b.dataset.tab);
  if (location.hash) history.replaceState(null, "", location.pathname);
}));

/* ------------------------------------------------------------ render */
function renderAll() {
  if (typeof novaRender === "function") novaRender();
  renderClips(); renderAway(); renderPending(); renderEvents(); renderRunForm(); renderSettings(); renderActions();
}

function renderClips(freshId) {
  const list = $("#clipList"); list.replaceChildren();
  if (!state.clips.length) { list.append(el("li", { class: "empty" }, "Copy something on the PC or phone and it shows up here.")); return; }
  for (const c of state.clips) list.append(clipItem(c, c.id === freshId));
}

function clipItem(c, fresh) {
  const meta = el("div", { class: "meta" }, el("span", { class: "tag " + c.source }, c.source === "pc" ? "PC" : "Phone"), ago(c.ts));
  const actions = el("div", { class: "actions" });
  let body;
  if (c.kind === "text") {
    body = el("div", { class: "text" });
    if (c.is_link) body.append(el("a", { href: c.text.trim(), target: "_blank", rel: "noopener" }, c.text.trim()));
    else body.textContent = c.text;
    actions.append(el("button", { class: "btn", onclick: () => guard(() => copyText(c.text), "Copied") }, "Copy"));
    if (c.is_link) actions.append(el("button", { class: "btn", onclick: () => guard(() => post("/api/open_url", { url: c.text.trim() }), "Opened on PC") }, "Open on PC"));
  } else if (c.kind === "image") {
    const src = authed(`/api/clip/${c.id}/image`);
    body = el("img", { class: "thumb", src, loading: "lazy", alt: "Copied image" });
    actions.append(
      el("button", { class: "btn", onclick: () => guard(() => copyImage(src), "Image copied") }, "Copy"),
      el("a", { class: "btn", href: src, download: `tether-${c.id}.png` }, "Save"));
  } else {
    body = el("div", {}, c.files.map((f, i) => {
      const href = authed(`/api/clip/${c.id}/file?i=${i}`);
      return el("div", {},
        f.image ? el("img", { class: "thumb", src: href + "&inline=1", loading: "lazy", alt: f.name }) : null,
        el("a", { class: "btn small", href, download: f.name, style: "margin-top:6px" }, `⬇ ${f.name} · ${bytes(f.size)}`));
    }));
  }
  if (c.kind !== "files") actions.append(el("button", { class: "btn", onclick: () => guard(() => post(`/api/clip/${c.id}/copy`), "On PC clipboard") }, "To PC"));
  actions.append(el("button", { class: "btn", "aria-label": "Delete", onclick: () => guard(() => api(`/api/clip/${c.id}`, { method: "DELETE" })) }, "✕"));
  return el("li", { class: "item" + (fresh ? " fresh" : "") }, meta, body, actions);
}

function renderAway() {
  $("#awayBtn").classList.toggle("on", state.away);
  $("#awaySwitch").checked = state.away;
}

function renderPending() {
  const box = $("#pendingList"); box.replaceChildren();
  for (const p of state.pending) {
    box.append(el("div", { class: "card pending" },
      el("strong", {}, `Claude wants to run a tool${p.project ? " · " + p.project : ""}`),
      el("div", { class: "detail" }, p.detail),
      el("div", { class: "row" },
        el("button", { class: "btn danger", onclick: () => decide(p.id, "deny") }, "Deny"),
        el("button", { class: "btn primary", onclick: () => decide(p.id, "allow") }, "Allow"))));
  }
  const b = $("#claudeBadge");
  b.textContent = state.pending.length; b.classList.toggle("hidden", !state.pending.length);
}
function decide(id, behavior) {
  guard(() => post("/api/claude/decide", { id, behavior }), behavior === "allow" ? "Allowed" : "Denied");
}

function renderEvents() {
  const list = $("#eventList"); list.replaceChildren();
  if (!state.claude_events.length) {
    list.append(el("li", { class: "empty" }, "When Claude finishes or needs you, it shows up here. Run hooks/install_hooks.py on the PC once to turn this on."));
    return;
  }
  for (const e of state.claude_events.slice(0, 40)) {
    list.append(el("li", { class: "item ev-" + e.kind },
      el("div", { class: "meta" }, ago(e.ts)), el("strong", {}, e.title),
      e.message ? el("div", { class: "text muted" }, e.message) : null));
  }
}

function renderRunForm() {
  const sel = $("#runProject"); const prev = sel.value || store.get("runProject");
  sel.replaceChildren(...state.settings.claude_projects.map(p => el("option", { value: p }, p.split(/[\\/]/).filter(Boolean).pop() || p)));
  if (prev && state.settings.claude_projects.includes(prev)) sel.value = prev;
  $("#noProjects").classList.toggle("hidden", state.settings.claude_projects.length > 0);
  $("#runMode").value = store.get("runMode", "manual") === "default" ? "manual" : store.get("runMode", "manual");
  if (!currentRun && state.runs.length) openRun(state.runs[0].id);
}

async function openRun(id) {
  const d = await guard(() => api(`/api/claude/run/${id}`));
  if (!d) return;
  currentRun = { id, run: d.run, events: d.events };
  renderRun(true);
}
function renderRun(full) {
  const v = $("#runView"); v.classList.remove("hidden");
  const r = currentRun.run;
  $("#runTitle").textContent = `${r.project} · ${r.status}${r.cost != null ? " · $" + r.cost.toFixed(3) : ""}`;
  $("#runStop").classList.toggle("hidden", r.status !== "running");
  if (full) { $("#runLog").replaceChildren(el("div", { class: "l-log" }, "› " + r.prompt)); currentRun.events.forEach(appendRunItem); }
}
function appendRunItem(it) {
  const log = $("#runLog");
  const pre = { tool: "⚙ ", tool_error: "✕ ", result: "", log: "" }[it.kind] ?? "";
  log.append(el("div", { class: "l-" + it.kind }, pre + it.text));
  log.scrollTop = log.scrollHeight;
}

function renderStats(s) {
  const tile = (label, val, pct) => el("div", { class: "stat" }, el("b", {}, val), el("span", {}, label),
    pct != null ? el("div", { class: "bar" }, el("i", { style: `width:${pct}%` })) : null);
  const up = s.uptime > 86400 ? Math.floor(s.uptime / 86400) + "d" : Math.floor(s.uptime / 3600) + "h " + Math.floor(s.uptime % 3600 / 60) + "m";
  const kids = [tile("CPU", Math.round(s.cpu) + "%", s.cpu), tile("RAM", Math.round(s.ram) + "%", s.ram),
    tile("Disk free", bytes(s.disk_free), s.disk), tile("Uptime", up)];
  if (s.battery) kids.push(tile(s.battery.plugged ? "Battery ⚡" : "Battery", Math.round(s.battery.percent) + "%", s.battery.percent));
  if (s.gpu) kids.splice(2, 0, tile(`GPU · ${s.gpu.temp}°C`, s.gpu.load + "%", s.gpu.load));
  $("#stats").replaceChildren(...kids);
}

function renderActions() {
  $("#actions").replaceChildren(...state.actions.map((name, i) =>
    el("button", { class: "btn", onclick: () => guard(() => post(`/api/action/${i}`), `Started ${name}`) }, name)));
}

function renderSettings() {
  const s = state.settings;
  $("#ntfyTopic").textContent = s.ntfy_topic;
  const host = s.ntfy_server.replace(/^https?:\/\//, "").replace(/\/$/, "");
  $("#ntfySubscribe").href = `ntfy://${host}/${s.ntfy_topic}`;
  $("#pushWhen").value = s.push_when;
  $("#setClipSync").checked = s.clipboard_sync;
  $("#setAutoCopy").checked = store.get("autoCopy", true);
  $("#setAutoSend").checked = store.get("autoSend", false);
  $("#setProjects").value = s.claude_projects.join("\n");
  $("#pairQr").src = authed("/api/pair.png");
  const u = state.urls;
  $("#pairUrls").textContent = [u.public && "Anywhere: " + u.public, "Home Wi-Fi: " + u.lan].filter(Boolean).join(" · ");
  $("#secureHint").textContent = canClipboard
    ? "Secure connection: automatic copy works."
    : "This page is on plain http, so the browser limits clipboard access: use the Copy buttons. For automatic copy and the share menu, open Tether over HTTPS (README → Tailscale) or on the PC at localhost.";
  $("#versionLine").textContent = `Tether ${state.version} · ${state.host}`;
  renderUpdate();
  $("#clipHint").textContent = canClipboard && store.get("autoCopy", true)
    ? "PC copies land on this device's clipboard while Tether is open."
    : "Tap Copy on an item to put it on this device.";
}

/* ------------------------------------------------------------ clipboard sync */
async function autoCopy(c) {
  if (!canClipboard || !store.get("autoCopy", true) || !document.hasFocus()) return;
  try {
    if (c.kind === "text") { await navigator.clipboard.writeText(c.text); lastSentHash = await sha(c.text); store.set("lastSentHash", lastSentHash); }
    else if (c.kind === "image") await copyImage(authed(`/api/clip/${c.id}/image`));
    else return;
    toast("Copied from PC");
  } catch { /* browser said no (no focus / permission): the Copy button still works */ }
}

async function sendClipboard(silent = false) {
  if (!canClipboard) {
    if (!silent) { $("#pasteBox").focus(); toast("Paste into the box below, then tap Copy to PC"); }
    return;
  }
  try {
    if (navigator.clipboard.read) {
      const items = await navigator.clipboard.read();
      for (const it of items) {
        const type = it.types.find(t => t.startsWith("image/"));
        if (type) {
          const blob = await it.getType(type);
          const h = blob.size + ":" + type;
          if (silent && h === lastSentHash) return;
          await uploadImage(blob); lastSentHash = h; store.set("lastSentHash", h); return;
        }
      }
    }
    const text = await navigator.clipboard.readText();
    if (!text) { if (!silent) toast("Your clipboard is empty"); return; }
    const h = await sha(text);
    if (silent && h === lastSentHash) return;
    await post("/api/clip", { text });
    lastSentHash = h; store.set("lastSentHash", h);
    toast("Sent to PC clipboard");
  } catch (e) {
    if (!silent) toast("Couldn't read the clipboard: " + (e.message || e), true);
  }
}
async function uploadImage(blob) {
  const fd = new FormData(); fd.append("file", blob, "clip.png");
  await api("/api/clip", { method: "POST", body: fd });
  toast("Image on PC clipboard");
}
async function uploadFiles(files) {
  const fd = new FormData();
  for (const f of files) fd.append("files", f, f.name);
  toast(`Sending ${files.length} file(s)…`);
  const r = await api("/api/files", { method: "POST", body: fd });
  toast(`Saved on PC: ${r.saved.map(s => s.name).join(", ")}`);
}

$("#sendClipBtn").addEventListener("click", () => sendClipboard(false));
$("#photoInput").addEventListener("change", (e) => { const f = e.target.files[0]; if (f) guard(() => uploadImage(f)); e.target.value = ""; });
$("#filesInput").addEventListener("change", (e) => { const fs = [...e.target.files]; if (fs.length) guard(() => uploadFiles(fs)); e.target.value = ""; });
$("#openRecvBtn").addEventListener("click", () => guard(() => post("/api/open_folder"), "Opened on PC"));
$("#sendTextBtn").addEventListener("click", () => {
  const text = $("#pasteBox").value; if (!text.trim()) return;
  guard(async () => { await post("/api/clip", { text }); $("#pasteBox").value = ""; }, "On PC clipboard");
});
$("#openLinkBtn").addEventListener("click", () => {
  const url = $("#pasteBox").value.trim();
  if (!/^https?:\/\//i.test(url)) return toast("That isn't a link (needs http:// or https://)", true);
  guard(async () => { await post("/api/open_url", { url }); $("#pasteBox").value = ""; }, "Opened on PC");
});
$("#clearClipsBtn").addEventListener("click", () => { if (confirm("Clear clipboard history?")) guard(() => api("/api/clips", { method: "DELETE" })); });

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && token && store.get("autoSend", false)) setTimeout(() => sendClipboard(true), 400);
});

/* Share menu (installed app over HTTPS): the service worker stashes shared items. */
async function handleShare() {
  if (!new URLSearchParams(location.search).has("share") || !("caches" in window)) return;
  history.replaceState(null, "", "/");
  const cache = await caches.open("tether-share");
  const meta = await cache.match("/share/meta");
  if (!meta) return;
  const { text, count } = await meta.json();
  const files = [];
  for (let i = 0; i < count; i++) {
    const r = await cache.match(`/share/file/${i}`);
    if (r) files.push(new File([await r.blob()], decodeURIComponent(r.headers.get("X-Name") || `file${i}`), { type: r.headers.get("Content-Type") || "" }));
  }
  await caches.delete("tether-share");
  if (files.length === 1 && files[0].type.startsWith("image/")) await guard(() => uploadImage(files[0]));
  else if (files.length) await guard(() => uploadFiles(files));
  if (text) await guard(() => post("/api/clip", { text }), "Shared text on PC clipboard");
}

/* ------------------------------------------------------------ trackpad */
(() => {
  const pad = $("#pad");
  let acc = { dx: 0, dy: 0, sy: 0 }, raf = 0, last = null, start = 0, maxTouches = 0, moved = 0;
  const speed = () => parseFloat($("#speed").value);
  $("#speed").value = store.get("speed", 1.8);
  $("#speed").addEventListener("change", (e) => store.set("speed", parseFloat(e.target.value)));
  const flush = () => {
    raf = 0;
    if (acc.dx || acc.dy) send({ type: "move", dx: acc.dx, dy: acc.dy });
    if (Math.abs(acc.sy) >= 1) send({ type: "scroll", dy: Math.round(acc.sy) });
    acc = { dx: 0, dy: 0, sy: 0 };
  };
  const center = (ts) => { let x = 0, y = 0; for (const t of ts) { x += t.clientX; y += t.clientY; } return { x: x / ts.length, y: y / ts.length, n: ts.length }; };
  pad.addEventListener("touchstart", (e) => {
    e.preventDefault(); pad.classList.add("active");
    if (e.touches.length === 1) { start = performance.now(); maxTouches = 0; moved = 0; }
    maxTouches = Math.max(maxTouches, e.touches.length);
    last = center(e.touches);
  }, { passive: false });
  pad.addEventListener("touchmove", (e) => {
    e.preventDefault();
    const c = center(e.touches);
    if (!last || c.n !== last.n) { last = c; return; }
    const dx = c.x - last.x, dy = c.y - last.y; last = c;
    moved += Math.abs(dx) + Math.abs(dy);
    if (c.n === 1) { acc.dx += dx * speed(); acc.dy += dy * speed(); }
    else acc.sy += dy * 4;
    if (!raf) raf = requestAnimationFrame(flush);
  }, { passive: false });
  pad.addEventListener("touchend", (e) => {
    e.preventDefault();
    if (e.touches.length) { last = center(e.touches); return; }
    pad.classList.remove("active"); last = null;
    if (moved < 8 && performance.now() - start < 260) send({ type: "click", button: maxTouches >= 2 ? "right" : "left" });
  }, { passive: false });
  // mouse fallback (testing on a PC)
  let dragging = false;
  pad.addEventListener("mousedown", (e) => { dragging = true; moved = 0; last = { x: e.clientX, y: e.clientY }; start = performance.now(); });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const dx = e.clientX - last.x, dy = e.clientY - last.y; last = { x: e.clientX, y: e.clientY };
    moved += Math.abs(dx) + Math.abs(dy); acc.dx += dx * speed(); acc.dy += dy * speed();
    if (!raf) raf = requestAnimationFrame(flush);
  });
  window.addEventListener("mouseup", () => {
    if (dragging && moved < 4 && performance.now() - start < 260) send({ type: "click", button: "left" });
    dragging = false;
  });
  $$("[data-click]").forEach(b => b.addEventListener("click", () => send({ type: "click", button: b.dataset.click })));
  $("#holdBtn").addEventListener("click", (e) => {
    const on = !e.currentTarget.classList.contains("on");
    e.currentTarget.classList.toggle("on", on);
    send({ type: "button", button: "left", down: on });
  });
})();

/* ------------------------------------------------------------ keys, typing, media */
$$("[data-key]").forEach(b => b.addEventListener("click", () => {
  if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
  send({ type: "key", combo: b.dataset.key, repeat: parseInt(b.dataset.repeat || "1", 10) });
  if (navigator.vibrate) navigator.vibrate(8);
}));
$("#typeForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("#typeInput").value; if (!text) return;
  send({ type: "text", text });
  if ($("#typeEnter").checked) send({ type: "key", combo: "enter" });
  $("#typeInput").value = "";
});
$("#typeEnter").checked = store.get("typeEnter", false);
$("#typeEnter").addEventListener("change", (e) => store.set("typeEnter", e.target.checked));

/* ------------------------------------------------------------ Claude */
function setAway(on) { guard(() => post("/api/away", { on }), on ? "Away mode on" : "Away mode off"); }
$("#awayBtn").addEventListener("click", () => setAway(!state.away));
$("#awaySwitch").addEventListener("change", (e) => setAway(e.target.checked));
$("#runMode").addEventListener("change", (e) => store.set("runMode", e.target.value));
$("#runProject").addEventListener("change", (e) => store.set("runProject", e.target.value));
$("#runForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const prompt = $("#runPrompt").value.trim();
  if (!prompt) return;
  const cwd = $("#runProject").value;
  const prev = state.runs.find(r => r.cwd === cwd && r.session_id);
  const resume = $("#runContinue").checked && prev ? prev.session_id : "";
  guard(async () => {
    const r = await post("/api/claude/run", { prompt, cwd, mode: $("#runMode").value, resume });
    $("#runPrompt").value = "";
    currentRun = { id: r.run.id, run: r.run, events: [] };
    renderRun(true);
  }, "Claude started on the PC");
});
$("#runStop").addEventListener("click", () => currentRun && guard(() => post(`/api/claude/run/${currentRun.id}/stop`), "Stopping"));
$("#clearEventsBtn").addEventListener("click", () => guard(() => api("/api/claude/events", { method: "DELETE" })));

/* ------------------------------------------------------------ PC */
let screenTimer = null;
async function refreshScreen() {
  const img = $("#screenImg");
  const w = Math.min(2400, Math.round(window.innerWidth * (window.devicePixelRatio || 1)));
  const src = authed(`/api/screen.jpg?w=${w}&_=${Date.now()}`);
  await new Promise((res) => { const pre = new Image(); pre.onload = pre.onerror = res; pre.src = src; img.src = src; });
  img.classList.remove("hidden");
}
$("#screenBtn").addEventListener("click", refreshScreen);
$("#screenLive").addEventListener("change", (e) => {
  clearInterval(screenTimer);
  if (e.target.checked) { refreshScreen(); screenTimer = setInterval(() => { if (!$("#tab-pc").classList.contains("hidden") && document.visibilityState === "visible") refreshScreen(); }, 1500); }
});
$("#urlForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const url = $("#urlInput").value.trim();
  guard(async () => { await post("/api/open_url", { url }); $("#urlInput").value = ""; }, "Opened on PC");
});
$$("[data-power]").forEach(b => b.addEventListener("click", () => {
  if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
  guard(() => post("/api/power", { action: b.dataset.power }), b.textContent + ": sent");
}));
$("#ringPcBtn").addEventListener("click", () => guard(() => post("/api/ring", { target: "pc" }), "PC is beeping"));
/* sound, screen and windows */
const sysOp = (body) => post("/api/sys", body);
function pressed(b, on, onText, offText) { b.setAttribute("aria-pressed", on ? "true" : "false"); b.textContent = on ? onText : offText; }
function renderSys(st) {
  if (st.volume != null && document.activeElement !== $("#sysVol")) { $("#sysVol").value = st.volume; $("#sysVolOut").textContent = st.volume + "%"; }
  $("#sysVol").disabled = st.volume == null;
  pressed($("#sysMute"), !!st.muted, "Unmute", "Mute");
  $("#sysMic").disabled = st.mic_muted == null;
  pressed($("#sysMic"), !!st.mic_muted, "Mic is off", "Mic is on");
  pressed($("#sysDark"), !!st.dark, "Dark mode", "Light mode");
  if ("brightness" in st) {
    $("#sysBrightWrap").classList.toggle("hidden", st.brightness == null);
    if (st.brightness != null) { $("#sysBright").value = st.brightness; $("#sysBrightOut").textContent = st.brightness + "%"; }
  }
  if (st.windows) renderWindows(st.windows);
}
function renderWindows(wins) {
  const acts = (w) => [
    el("button", { class: "btn small", onclick: () => winAct(w, "focus") }, "Show"),
    el("button", { class: "btn small", onclick: () => winAct(w, w.minimized ? "restore" : "minimize") }, w.minimized ? "Restore" : "Hide"),
    el("button", { class: "btn small", onclick: () => { if (confirm(`Close ${w.app || "this window"} on the PC? It may ask to save first.`)) winAct(w, "close"); } }, "Close"),
  ];
  $("#winList").replaceChildren(...(wins.length ? wins.map(w => el("li", { class: "item win" + (w.active ? " active" : "") },
    el("div", { class: "win-name" }, el("strong", {}, w.app || "Window"), el("div", { class: "muted" }, w.title)),
    el("div", { class: "win-acts" }, ...acts(w)))) : [el("li", { class: "item muted" }, "No windows open.")]));
}
async function winAct(w, action) {
  await guard(() => sysOp({ op: "window", id: w.id, action }));
  setTimeout(loadSys, 350);
}
async function loadSys(full) {
  try { renderSys(await api("/api/sys" + (full ? "?brightness=1" : ""))); } catch (e) { /* offline: keep the last view */ }
}
let volTimer = null;
$("#sysVol").addEventListener("input", (e) => {
  $("#sysVolOut").textContent = e.target.value + "%";
  clearTimeout(volTimer); volTimer = setTimeout(() => guard(() => sysOp({ op: "volume", level: +e.target.value })), 120);
});
$("#sysBright").addEventListener("change", (e) => guard(async () => { const r = await sysOp({ op: "brightness", level: +e.target.value }); $("#sysBrightOut").textContent = r.brightness + "%"; }));
$("#sysBright").addEventListener("input", (e) => { $("#sysBrightOut").textContent = e.target.value + "%"; });
$("#sysMute").addEventListener("click", () => guard(async () => { const r = await sysOp({ op: "mute" }); pressed($("#sysMute"), r.muted, "Unmute", "Mute"); }));
$("#sysMic").addEventListener("click", () => guard(async () => { const r = await sysOp({ op: "mic" }); pressed($("#sysMic"), r.mic_muted, "Mic is off", "Mic is on"); }));
$("#sysDark").addEventListener("click", () => guard(async () => {
  const r = await sysOp({ op: "dark", on: $("#sysDark").getAttribute("aria-pressed") !== "true" }); pressed($("#sysDark"), r.dark, "Dark mode", "Light mode");
}));
$("#sysSettings").addEventListener("change", (e) => {
  const page = e.target.value, label = e.target.selectedOptions[0].textContent; e.target.selectedIndex = 0;
  guard(() => sysOp({ op: "settings", page }), "Opened " + label + " on the PC");
});
$("#sysDesktop").addEventListener("click", () => guard(async () => { await sysOp({ op: "desktop" }); setTimeout(loadSys, 350); }));
$("#winBtn").addEventListener("click", () => loadSys());
async function loadNet() {
  const n = await api("/api/sys/net").catch(() => null); if (!n) return;
  $("#sysNet").textContent = [n.ip && "IP " + n.ip, n.wifi ? "Wi-Fi " + n.wifi + (n.signal ? " (" + n.signal + ")" : "") : (n.adapters[0] || {}).name,
    n.online ? "internet OK" : "no internet"].filter(Boolean).join(" · ");
}
$("#procBtn").addEventListener("click", loadProcs);
async function loadProcs() {
  const procs = await guard(() => api("/api/processes")); if (!procs) return;
  $("#procList").replaceChildren(...procs.map(p => el("li", { class: "item" },
    el("div", {}, el("strong", {}, p.name), el("div", { class: "muted" }, `${bytes(p.mem)}${p.count > 1 ? " · " + p.count + " processes" : ""}`)),
    el("button", { class: "btn small danger", onclick: () => {
      if (!confirm(`End ${p.name} on the PC? Unsaved work in it is lost.`)) return;
      guard(async () => { const r = await post("/api/kill", { name: p.name }); toast(`Ended ${r.killed} process(es)`); loadProcs(); });
    } }, "End"))));
}

/* ------------------------------------------------------------ settings */
$("#copyTopic").addEventListener("click", () => guard(() => copyText(state.settings.ntfy_topic), "Topic copied"));
$("#testPush").addEventListener("click", () => guard(async () => {
  const r = await post("/api/test_push"); toast(r.sent ? "Test sent — check your notifications" : "ntfy didn't accept it (offline or turned off)", !r.sent);
}));
$("#pushWhen").addEventListener("change", (e) => guard(() => post("/api/settings", { push_when: e.target.value }), "Saved"));
$("#setClipSync").addEventListener("change", (e) => guard(() => post("/api/settings", { clipboard_sync: e.target.checked }), "Saved"));
$("#setAutoCopy").addEventListener("change", (e) => { store.set("autoCopy", e.target.checked); renderSettings(); });
$("#setAutoSend").addEventListener("change", (e) => store.set("autoSend", e.target.checked));
$("#saveProjects").addEventListener("click", () => guard(() =>
  post("/api/settings", { claude_projects: $("#setProjects").value.split("\n").map(s => s.trim()).filter(Boolean) }), "Projects saved"));
$("#unpairBtn").addEventListener("click", () => { if (confirm("Unpair this device? You'll need the QR code again.")) unpair(); });

let installEvt = null;
window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); installEvt = e; $("#installBtn").hidden = false; });
$("#installBtn").addEventListener("click", async () => { if (installEvt) { installEvt.prompt(); installEvt = null; $("#installBtn").hidden = true; } });

/* ------------------------------------------------------------ ring (find my phone) */
let ringCtx = null, ringTimer = null;
function buzz() { if (navigator.vibrate) navigator.vibrate([120, 80, 120]); }
function startRing() {
  $("#ring").classList.remove("hidden");
  try {
    ringCtx = new (window.AudioContext || window.webkitAudioContext)();
    const beep = () => {
      const o = ringCtx.createOscillator(), g = ringCtx.createGain();
      o.frequency.value = 880; o.type = "square"; g.gain.value = 0.25;
      o.connect(g).connect(ringCtx.destination); o.start(); o.stop(ringCtx.currentTime + 0.35);
    };
    beep(); ringTimer = setInterval(beep, 700);
  } catch {}
  if (navigator.vibrate) navigator.vibrate([400, 200, 400, 200, 400, 200, 400]);
}
$("#ringStop").addEventListener("click", () => {
  $("#ring").classList.add("hidden"); clearInterval(ringTimer);
  if (ringCtx) ringCtx.close(); ringCtx = null;
});

/* ------------------------------------------------------------ updates */
function renderUpdate() {
  const u = state && state.update;
  if (!u) return;
  const st = $("#updStatus");
  if (u.busy === "installing") st.textContent = "Installing the update… Tether restarts by itself.";
  else if (u.busy === "checking") st.textContent = "Checking…";
  else if (u.available) st.textContent = `Version ${u.latest.version} is out (you have ${u.current}).`;
  else if (u.error) st.textContent = u.error;
  else if (u.checked) st.textContent = `Up to date · version ${u.current}${u.latest ? "" : " (no releases yet)"}.`;
  else st.textContent = `Version ${u.current}.`;
  st.classList.toggle("new", !!u.available);
  const notes = $("#updNotes");
  notes.textContent = u.available && u.latest.notes ? u.latest.notes.slice(0, 600) : "";
  notes.classList.toggle("hidden", !notes.textContent);
  $("#updInstall").classList.toggle("hidden", !u.available || !!u.busy);
  $("#updCheck").disabled = !!u.busy;
  $("#updAutoCheck").checked = u.auto_check;
  $("#updAutoInstall").checked = u.auto_install;
  $("#updRepo").textContent = "github.com/" + u.repo;
  $("#updRepo").href = "https://github.com/" + u.repo + "/releases";
  const badge = $(".bottom [data-tab=settings]");
  badge.classList.toggle("has-update", !!u.available);
}
$("#updCheck").addEventListener("click", () => guard(() => post("/api/update/check")));
$("#updInstall").addEventListener("click", () => guard(() => post("/api/update/install")));
$("#updAutoCheck").addEventListener("change", (e) => guard(() => post("/api/update/settings", { auto_check: e.target.checked })));
$("#updAutoInstall").addEventListener("change", (e) => guard(() => post("/api/update/settings", { auto_install: e.target.checked })));

/* ------------------------------------------------------------ pair the phone app */
let pairTimer = null;
$("#pairCodeBtn").addEventListener("click", () => guard(async () => {
  const r = await post("/api/pair/code");
  $("#pairCode").textContent = r.code.slice(0, 3) + " " + r.code.slice(3);
  $("#pairAppQr").src = authed("/api/pair_app.png") + "&n=" + r.code;
  $("#pairCodeBox").classList.remove("hidden");
  clearInterval(pairTimer);
  const tick = () => {
    const left = Math.round(r.expires - Date.now() / 1000);
    if (left <= 0) { clearInterval(pairTimer); $("#pairCodeBox").classList.add("hidden"); return; }
    $("#pairCodeLeft").textContent = `Good for ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} more. One use.`;
  };
  tick(); pairTimer = setInterval(tick, 1000);
}));

/* ------------------------------------------------------------ start */
async function start() {
  readHashToken();
  token = store.get("token");
  if (!token) { $("#pair").classList.remove("hidden"); $("#app").classList.add("hidden"); return; }
  $("#pair").classList.add("hidden"); $("#app").classList.remove("hidden");
  const want = (location.hash.match(/^#(nova|sync|control|claude|pc|settings)$/) || [])[1];
  if (MINI) $("#tab-nova").classList.remove("hidden");
  else showTab(want || store.get("tab", "nova"));
  try {
    state = await api("/api/state");
    loadedVersion = state.version;
    renderAll();
    api("/api/stats").then(renderStats).catch(() => {});
  } catch (e) { if (token) toast(e.message, true); }
  if (!ws || ws.readyState > 1) connect();
  handleShare();
  if (store.get("autoSend", false)) setTimeout(() => sendClipboard(true), 600);
}
if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(() => {});
start();
