/* Nova: voice assistant screen, HUD, wake word and the mini pop-up window.
   Uses helpers from app.js (state, api, post, authed, store, toast, el, guard, MINI, QS). */
"use strict";

const NOVA_ORIGIN = Math.random().toString(36).slice(2, 10);
const NOVA_DEVICE = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname) ? "pc" : "phone";
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
const PC_APP = QS.get("app") === "pc";   // inside Tether.exe: WebView2 has no speech recogniser, the PC's own (Whisper) listens
const canListen = !!(SR && (window.isSecureContext || window.TetherAndroid)) && !PC_APP;
const SERVER_VOICE = MINI;     // the mini window speaks through the PC speakers (no autoplay limits)

let novaState = "idle";        // idle | listening | thinking | speaking
let awaiting = false;          // a request of ours is still running
let recog = null;
let heardFinal = false;
let speakQueue = [];
let speaking = false;
let serverSpeaking = false;
let audioEl = null, audioCtx = null, analyser = null, fxWet = null, freq = null;
let orbRunning = false;
let wake = null, wakeWanted = false, pendingListen = false;
let routinesDraft = null;
let pcHearing = false;         // the PC's own listener (Hey Nova / hotkey) is hearing us

const nset = () => (state && state.nova && state.nova.settings) || {};
const novaName = () => nset().name || "Nova";

/* ------------------------------------------------------------ render */
function novaRender() {
  if (!state || !state.nova) return;
  $("#novaInput").placeholder = `Ask ${novaName()} anything…`;
  $(".bottom [data-tab=nova] span").textContent = novaName();
  $("#wakeLabel").textContent = `“Hey ${novaName()}”`;
  if (MINI) document.title = `${novaName()} · Tether`;
  renderChat();
  renderReminders();
  renderLists();
  renderNovaSettings();
  renderMemory();
  renderRoutines();
  if (!state.nova.ai) setCaption(`Claude Code isn't installed on the PC, so ${novaName()} only knows instant commands.`);
  if (MINI && QS.get("listen") === "1" && !novaRender.listened) { novaRender.listened = true; setTimeout(startListening, 250); }
}

function renderChat() {
  const list = $("#novaChat");
  const msgs = state.nova.history.slice(MINI ? -6 : -30);
  list.replaceChildren(...msgs.map(bubble));
  requestAnimationFrame(() => { list.scrollTop = list.scrollHeight; });
  if (!msgs.length) list.append(el("li", { class: "empty" },
    `Try "Hey ${novaName()}, what's on my screen?", "focus mode", "add milk to my shopping list", "set a timer for 10 minutes", "find my phone", or anything else.`));
}

function bubble(m) {
  const tag = m.fast ? "instant" : m.model && m.model !== "haiku" ? "thought harder" : "";
  const who = m.role === "nova"
    ? el("div", { class: "who" }, el("b", {}, novaName()), tag,
        el("button", { class: "replay", "aria-label": "Say it again", onclick: () => { unlockAudio(); speak(m.text, true); } }, "↻"))
    : el("div", { class: "who" }, m.device === "pc" ? "You · PC" : "You · phone");
  const tools = m.steps && m.steps.length ? el("div", { class: "tools" }, m.steps.map(s => el("span", {}, s))) : null;
  return el("li", { class: "bubble " + (m.role === "nova" ? "nova" : "user") }, who, m.text, tools);
}

function addMsg(m) {
  state.nova.history.push(m);
  const list = $("#novaChat");
  const empty = list.querySelector(".empty"); if (empty) empty.remove();
  list.append(bubble(m));
  if (MINI) while (list.children.length > 6) list.firstElementChild.remove();
  list.scrollTo({ top: list.scrollHeight, behavior: "smooth" });
}

function renderReminders() {
  const box = $("#remindersBox");
  box.replaceChildren(...state.nova.reminders.map(r => el("div", { class: "reminder" },
    el("span", {}, `${r.kind === "timer" ? "⏱" : "⏰"} ${r.when_spoken}${r.repeat ? " · " + (r.repeat === "daily" ? "every day" : "weekdays") : ""} · ${r.text}`),
    el("button", { "aria-label": "Cancel", onclick: () => guard(() => api(`/api/reminder/${r.id}`, { method: "DELETE" })) }, "✕"))));
  renderHudSide();
}

function renderLists() {
  const lists = state.nova.lists || {};
  const box = $("#listsBox");
  box.replaceChildren(...Object.entries(lists).map(([name, items]) => {
    const input = el("input", { placeholder: "Add…", "aria-label": `Add to ${name}`, enterkeyhint: "done" });
    const form = el("form", { class: "list-add" }, input);
    form.addEventListener("submit", (e) => {
      e.preventDefault(); const v = input.value.trim(); if (!v) return;
      input.value = ""; guard(() => post("/api/lists", { list: name, item: v }));
    });
    return el("details", { class: "listcard", open: store.get("listOpen." + name, false) || null },
      el("summary", {}, el("b", {}, name[0].toUpperCase() + name.slice(1)), el("span", {}, String(items.length))),
      el("ul", {}, items.map((it, i) => el("li", {}, el("span", {}, it),
        el("button", { "aria-label": "Remove", onclick: () => guard(() => api(`/api/lists/${encodeURIComponent(name)}/${i}`, { method: "DELETE" })) }, "✕")))),
      form);
  }));
  $$("#listsBox details").forEach(d => d.addEventListener("toggle", () => store.set("listOpen." + d.querySelector("b").textContent.toLowerCase(), d.open)));
  renderHudSide();
}

function renderMemory() {
  const mem = state.nova.memory || [];
  $("#memList").replaceChildren(...(mem.length ? mem.map((f, i) => el("li", { class: "item" }, el("span", {}, f),
    el("button", { class: "btn small", "aria-label": "Forget", onclick: () => guard(() => api(`/api/memory/${i}`, { method: "DELETE" })) }, "✕")))
    : [el("li", { class: "empty" }, "Nothing yet.")]));
}

// Sets a field from the PC's settings, unless you're in the middle of changing it.
function setField(id, prop, value) {
  const f = $(id);
  if (f && f !== document.activeElement) f[prop] = value;
}

function renderNovaSettings() {
  const a = nset();
  setField("#aName", "value", a.name || "Nova");
  setField("#aUser", "value", a.user_name || "");
  const sel = $("#aVoice");
  if (sel !== document.activeElement) {
    sel.replaceChildren(...state.nova.voices.map(v => el("option", { value: v.id }, v.label)),
      el("option", { value: "device" }, "This device's own voice (offline)"));
    sel.value = store.get("deviceVoice", false) || !state.nova.neural_voice ? "device" : a.voice;
  }
  if ($("#aPers") !== document.activeElement) {
    $("#aPers").replaceChildren(...(state.nova.personalities || []).map(p => el("option", { value: p.id }, p.label)));
    $("#aPers").value = a.personality || "classic";
  }
  setField("#aRate", "value", parseInt(a.rate, 10) || 0);
  setField("#aPitch", "value", parseInt(a.pitch, 10) || 0);
  $("#aFx").checked = store.get("voiceFx", false);
  setField("#aPc", "checked", !!a.speak_on_pc);
  setField("#aAnnounce", "checked", !!a.announce);
  setField("#aWeb", "checked", a.web !== false);
  setField("#aModel", "value", a.model || "auto");
  setField("#aLang", "value", a.language || "en-US");
  setField("#aLoc", "value", a.location || "");
  setField("#aHotkey", "value", a.hotkey || "");
  const hk = state.nova.hotkey || {};
  $("#aHotkeyHint").textContent = hk.error ? `Not active: ${hk.error}. Try another combination.`
    : hk.ok ? `Press ${hk.combo.toUpperCase()} anywhere on the PC: a chime, then just talk.` : "Off.";
  const ls = a.listen || {};
  setField("#aWakePc", "checked", !!ls.wake);
  setField("#aListenModel", "value", ls.model || "small");
  setField("#aFollow", "checked", ls.follow_up !== false);
  $$(".nova-name").forEach(n => { n.textContent = novaName(); });
  renderListenHint();
  setField("#aBrief", "value", a.briefing_time || "");
  const al = a.alerts || {};
  setField("#alBattery", "checked", al.battery !== false); setField("#alDisk", "checked", al.disk !== false);
  setField("#alCpu", "checked", al.cpu !== false); setField("#alDownloads", "checked", al.downloads !== false);
  $("#aHint").textContent = canListen ? ""
    : "To talk from this device, open Tether over HTTPS (Tailscale) or use the Tether phone app; until then, use your keyboard's microphone.";
  $("#speakHere").checked = store.get("speakHere", true);
  $("#convMode").checked = store.get("convMode", false);
  // "Hey Nova" on the Nova tab switches the PC's own background listener (the same switch as in Settings).
  $("#wakeWrap").classList.toggle("hidden", NOVA_DEVICE !== "pc" || MINI);
  setField("#wakeWord", "checked", !!ls.wake);
  wakeWanted = false;
}

function renderListenHint() {
  const l = state.nova.listen || {}, ls = nset().listen || {};
  let t, cls = "";
  if (l.state === "installing") t = `Getting the speech engine ready… ${Math.round((l.progress || 0) * 100)}% (only the first time)`;
  else if (l.state === "loading") t = (l.detail || "Loading the speech model") + "…";
  else if (l.state === "error") { t = l.detail || "The speech engine stopped."; cls = "bad"; }
  else if (l.state === "wake") { t = `Listening. Say “Hey ${novaName()}, …” any time.`; cls = "on"; }
  else if (["listening", "hearing", "thinking"].includes(l.state)) { t = l.detail || "Listening…"; cls = "on"; }
  else t = (ls.wake ? "Starting…" : "Off. The keyboard shortcut and the mic button still work.")
    + (l.installed ? "" : " The first time, it downloads the speech engine (about 350 MB in all).");
  const h = $("#aListenHint");
  h.textContent = t; h.className = "listen-status " + cls;
  const devs = l.devices || [], mic = $("#aMic");
  if (mic !== document.activeElement) {
    mic.replaceChildren(el("option", { value: "" }, "Windows default microphone"), ...devs.map(d => el("option", { value: d }, d)));
    if (ls.device && !devs.includes(ls.device)) mic.append(el("option", { value: ls.device }, ls.device + " (not found)"));
    mic.value = ls.device || "";
  }
  mic.closest(".field").classList.toggle("hidden", !devs.length && !ls.device);
  const heard = l.recent || [];
  $("#aHeardBox").classList.toggle("hidden", !heard.length);
  $("#aHeard").replaceChildren(...heard.slice(0, 5).map(r => el("li", { class: r.woke ? "woke" : "" },
    el("span", { class: "t" }, r.t), el("span", {}, (r.woke ? "✓ " : "") + r.text))));
}

/* ------------------------------------------------------------ routines editor (Settings) */
function renderRoutines() {
  if (!routinesDraft || !$("#routineList").contains(document.activeElement)) routinesDraft = structuredClone(state.nova.routines || []);
  else return;
  $("#routineList").replaceChildren(...routinesDraft.map((r, i) => {
    const name = el("input", { value: r.name, "aria-label": "Routine name", placeholder: "Name" });
    const trig = el("input", { value: (r.triggers || []).join(", "), placeholder: "Also starts with… (comma separated)", "aria-label": "Trigger phrases" });
    const steps = el("textarea", { rows: Math.min(8, Math.max(3, r.steps.length + 1)), "aria-label": "Steps" });
    steps.value = r.steps.join("\n");
    name.oninput = () => { r.name = name.value; };
    trig.oninput = () => { r.triggers = trig.value.split(",").map(s => s.trim()).filter(Boolean); };
    steps.oninput = () => { r.steps = steps.value.split("\n").map(s => s.trim()).filter(Boolean); };
    return el("div", { class: "routine" },
      el("div", { class: "row" }, name,
        el("button", { class: "btn small", onclick: () => { unlockAudio(); ask(r.name); } }, "Run"),
        el("button", { class: "btn small danger", "aria-label": "Delete routine", onclick: () => { routinesDraft.splice(i, 1); state.nova.routines = routinesDraft; routinesDraft = null; saveRoutines(); } }, "✕")),
      trig, steps);
  }));
}
function saveRoutines() {
  const list = (routinesDraft || state.nova.routines).filter(r => r.name && r.name.trim() && r.steps.length);
  return guard(() => post("/api/routines", { routines: list }), "Routines saved");
}
$("#routineAdd").addEventListener("click", () => {
  routinesDraft = routinesDraft || structuredClone(state.nova.routines || []);
  routinesDraft.push({ name: "", triggers: [], steps: [] });
  state.nova.routines = routinesDraft; routinesDraft = null; renderRoutines();
  const inputs = $$("#routineList .routine input"); if (inputs.length) inputs[inputs.length - 2].focus();
});
$("#routineSave").addEventListener("click", () => { saveRoutines(); });

/* ------------------------------------------------------------ messages from the PC */
function novaOnMessage(m) {
  if (!state || !state.nova) return;
  const mine = m.origin === NOVA_ORIGIN;
  if (m.origin === "voice" && !MINI) {   // heard by the PC's own listener: show it here, the PC speakers talk
    switch (m.type) {
      case "nova_chunk": setCaption(m.text); break;
      case "nova_step": $("#novaSteps").textContent = m.label; break;
      case "nova_state":
        if (m.state === "thinking") { setState("thinking"); $("#novaSteps").textContent = m.deep ? "Thinking it through" : "Thinking"; }
        else $("#novaSteps").textContent = "";
        break;
      case "nova_audio": setState(m.state === "speaking" ? "speaking" : "idle"); break;
      case "nova_msg":
        addMsg(m.msg); renderHudSide();
        if (m.msg.role === "nova") { setCaption(m.msg.text); $("#novaSteps").textContent = ""; if (novaState === "thinking") setState("idle"); }
        else setCaption("“" + m.msg.text + "”");
        break;
    }
    return;
  }
  switch (m.type) {
    case "listen":
      state.nova.listen = m.listen;
      renderListenHint();
      if (MINI) break;
      if (["listening", "hearing"].includes(m.listen.state)) {
        pcHearing = true; setState("listening"); setCaption(m.listen.detail || "Listening…");
      } else if (pcHearing) {
        pcHearing = false;
        if (m.listen.state === "thinking") setCaption("“" + m.listen.detail + "”");
        else if (novaState === "listening") setState("idle");
      }
      break;
    case "nova_msg":
      addMsg(m.msg);
      if (m.msg.role === "nova" && mine) {
        awaiting = false;
        setCaption(m.msg.text); $("#novaSteps").textContent = "";
        if (SERVER_VOICE) { if (!serverSpeaking) { setState("idle"); afterTurn(); } }
        else if (m.msg.streamed) { if (!speaking) { setState("idle"); afterTurn(); } }
        else if (store.get("speakHere", true)) speak(m.msg.text);
        else { setState("idle"); afterTurn(); }
      } else if (m.msg.role === "user" && !mine) setCaption("“" + m.msg.text + "”");
      renderHudSide();
      break;
    case "nova_chunk":
      if (mine) {
        setCaption(m.text);
        if (!SERVER_VOICE && store.get("speakHere", true)) speak(m.text);
      }
      break;
    case "nova_audio":   // the PC speakers started/finished talking for us
      if (mine || (SERVER_VOICE && !m.origin)) {
        serverSpeaking = m.state === "speaking";
        if (serverSpeaking) setState("speaking");
        else if (!awaiting) { setState("idle"); afterTurn(); }
        else setState("thinking");
      }
      break;
    case "nova_state":
      if (mine || !m.origin) {
        if (m.state === "thinking") {
          if (novaState !== "speaking") setState("thinking");
          $("#novaSteps").textContent = m.deep ? "Thinking it through" : "Thinking";
        } else { $("#novaSteps").textContent = ""; if (novaState === "thinking") setState("idle"); }
      }
      break;
    case "nova_step":
      if (mine) $("#novaSteps").textContent = m.label;
      break;
    case "nova_say":
      if (SERVER_VOICE) break;
      if (store.get("announceHere", true) && state.nova.settings.announce && document.visibilityState === "visible") {
        setCaption(m.text); speak(m.text);
      }
      break;
    case "summon":
      if (MINI) { unlockAudio(); stopSpeaking(); startListening(); }
      break;
    case "nova_history": state.nova.history = m.history; renderChat(); setCaption("Fresh start."); break;
    case "reminders": state.nova.reminders = m.reminders; renderReminders(); break;
    case "lists": state.nova.lists = m.lists; renderLists(); break;
    case "routines": state.nova.routines = m.routines; routinesDraft = null; renderRoutines(); break;
    case "memory": state.nova.memory = m.memory; renderMemory(); break;
  }
}

function setCaption(t) {
  const s = t.length > 220 ? t.slice(0, 217) + "…" : t;
  $("#novaCaption").textContent = s;
}
function setState(s) {
  novaState = s;
  $("#micBtn").classList.toggle("live", s === "listening");
  document.documentElement.dataset.nova = s;
  if (s === "idle") scheduleWake(); else stopWake();
}

/* ------------------------------------------------------------ asking */
async function ask(text) {
  text = text.trim(); if (!text) return;
  stopSpeaking();
  setCaption("“" + text + "”");
  awaiting = true;
  setState("thinking"); $("#novaSteps").textContent = "Thinking";
  try { await post("/api/nova", { text, device: NOVA_DEVICE, origin: NOVA_ORIGIN, speak: SERVER_VOICE ? "pc" : "" }); }
  catch (e) { awaiting = false; setState("idle"); $("#novaSteps").textContent = ""; toast(e.message, true); }
}

$("#novaForm").addEventListener("submit", (e) => {
  e.preventDefault(); unlockAudio();
  const t = $("#novaInput").value; $("#novaInput").value = ""; ask(t);
});
$$("#novaChips [data-say]").forEach(b => b.addEventListener("click", () => { unlockAudio(); ask(b.dataset.say); }));
$("#speakHere").addEventListener("change", (e) => { store.set("speakHere", e.target.checked); if (!e.target.checked) stopSpeaking(); });
$("#convMode").addEventListener("change", (e) => {
  store.set("convMode", e.target.checked);
  if (e.target.checked && !canListen) toast("Conversation mode needs voice input (HTTPS or localhost).", true);
});
$("#wakeWord").addEventListener("change", (e) => {
  unlockAudio();
  const on = e.target.checked;
  $("#aWakePc").checked = on;
  guard(() => post("/api/nova/settings", { listen_wake: on }),
    on ? `Say “Hey ${novaName()}” any time, even with the window closed` : `“Hey ${novaName()}” off`);
});

/* ------------------------------------------------------------ listening */
function toggleListen() {
  unlockAudio();
  if (speaking || serverSpeaking) stopSpeaking();
  if (novaState === "listening") { recog && recog.stop(); return; }
  if (PC_APP) {
    post("/api/listen").then(r => { if (r && r.native === false) post("/api/summon").catch(() => {}); }).catch(() => {});
    return;
  }
  if (!canListen) { $("#novaInput").focus(); toast("Use your keyboard's mic to talk (voice input needs HTTPS — see Settings)."); return; }
  startListening();
}
function startListening() {
  if (!canListen) return;
  if (wake) { pendingListen = true; try { wake.abort(); } catch {} return; }  // one recogniser at a time
  try {
    recog = new SR();
    recog.lang = nset().language || "en-US";
    recog.interimResults = true;
    recog.maxAlternatives = 1;
    heardFinal = false;
    recog.onstart = () => { setState("listening"); setCaption("Listening…"); $("#novaSteps").textContent = ""; };
    recog.onresult = (e) => {
      let interim = "", final = "";
      for (const r of e.results) (r.isFinal ? (final += r[0].transcript) : (interim += r[0].transcript));
      setCaption("“" + (final || interim) + "”");
      if (final && !heardFinal) { heardFinal = true; recog.stop(); ask(final); }
    };
    recog.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") toast("Microphone blocked. Allow it in the browser's site settings.", true);
      else if (e.error !== "no-speech" && e.error !== "aborted") toast("Voice input: " + e.error, true);
    };
    recog.onend = () => { recog = null; if (novaState === "listening") { setState("idle"); if (!heardFinal) setCaption("Tap the orb and talk"); } };
    recog.start();
  } catch (e) { toast("Couldn't start the microphone: " + e.message, true); }
}
$("#micBtn").addEventListener("click", toggleListen);
$("#orbBtn").addEventListener("click", toggleListen);

function afterTurn() {
  const visible = document.visibilityState === "visible" && (MINI || !$("#tab-nova").classList.contains("hidden") || !$("#hud").classList.contains("hidden"));
  if (store.get("convMode", false) && canListen && visible)
    setTimeout(() => { if (novaState === "idle" && !speaking && !serverSpeaking) startListening(); }, 350);
}

/* ------------------------------------------------------------ wake word ("Hey Nova") */
function scheduleWake() { if (wakeWanted && !wake && !recog) setTimeout(() => { if (novaState === "idle" && !speaking && !recog) startWake(); }, 500); }
function stopWake() { if (wake) { try { wake.abort(); } catch {} } }
function startWake() {
  if (!wakeWanted || wake || recog || novaState !== "idle") return;
  try {
    const w = new SR();
    w.lang = nset().language || "en-US";
    w.continuous = true; w.interimResults = true;
    w.onresult = (e) => {
      const name = novaName().toLowerCase();
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        const tr = r[0].transcript.toLowerCase();
        const at = tr.indexOf(name);
        if (at < 0) continue;
        if (!r.isFinal) { $("#novaSteps").textContent = "…"; continue; }
        const cmd = r[0].transcript.slice(at + name.length).replace(/^[\s,.!?]+/, "").trim();
        chime();
        if (cmd.length > 2) { w.onend = () => { wake = null; ask(cmd); }; try { w.abort(); } catch {} }
        else { pendingListen = true; try { w.abort(); } catch {} }
        return;
      }
    };
    w.onerror = (e) => { if (e.error === "not-allowed") { wakeWanted = false; store.set("wake", false); $("#wakeWord").checked = false; toast("Microphone blocked, wake word turned off.", true); } };
    w.onend = () => {
      wake = null;
      if (pendingListen) { pendingListen = false; startListening(); return; }
      scheduleWake();
    };
    wake = w;
    w.start();
  } catch { wake = null; }
}
function chime() {
  if (!audioCtx) return;
  const o = audioCtx.createOscillator(), g = audioCtx.createGain();
  o.type = "sine"; o.frequency.setValueAtTime(880, audioCtx.currentTime); o.frequency.linearRampToValueAtTime(1320, audioCtx.currentTime + 0.12);
  g.gain.setValueAtTime(0.0001, audioCtx.currentTime); g.gain.exponentialRampToValueAtTime(0.15, audioCtx.currentTime + 0.02);
  g.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + 0.25);
  o.connect(g).connect(audioCtx.destination); o.start(); o.stop(audioCtx.currentTime + 0.26);
}

/* ------------------------------------------------------------ speaking */
function unlockAudio() {
  if (audioCtx) { if (audioCtx.state === "suspended") audioCtx.resume(); return; }
  try {
    audioEl = new Audio(); audioEl.preload = "auto";
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const src = audioCtx.createMediaElementSource(audioEl);
    analyser = audioCtx.createAnalyser(); analyser.fftSize = 128; analyser.smoothingTimeConstant = 0.75;
    freq = new Uint8Array(analyser.frequencyBinCount);
    // dry path + a short feedback delay (comb filter) = subtle synthetic shimmer when the effect is on
    const dry = audioCtx.createGain();
    const delay = audioCtx.createDelay(0.05); delay.delayTime.value = 0.011;
    const fb = audioCtx.createGain(); fb.gain.value = 0.32;
    fxWet = audioCtx.createGain(); fxWet.gain.value = store.get("voiceFx", false) ? 0.38 : 0;
    src.connect(analyser); analyser.connect(dry); dry.connect(audioCtx.destination);
    analyser.connect(delay); delay.connect(fb); fb.connect(delay); delay.connect(fxWet); fxWet.connect(audioCtx.destination);
    audioEl.addEventListener("ended", onSpeechEnd);
    audioEl.addEventListener("error", () => { if (speaking) fallbackSpeak(currentText); });
  } catch { audioCtx = null; }
}

let currentText = "";
/* Long replies are spoken sentence by sentence so the first words start sooner;
   later sentences are fetched in the background so they're ready in time. */
function chunks(text) {
  const parts = text.replace(/\s+/g, " ").match(/[^.!?؟]+[.!?؟]+["')\]]*\s*|[^.!?؟]+$/g) || [text];
  const out = [];
  for (const p of parts) {
    if (out.length && (out[out.length - 1].length < 40 || p.trim().length < 12)) out[out.length - 1] += p;
    else out.push(p);
  }
  return out.map(s => s.trim()).filter(Boolean);
}
function ttsUrl(text) { return authed("/api/tts?text=" + encodeURIComponent(text.slice(0, 1500))); }
function speak(text, now = false) {
  if (!text) return;
  if (now) stopSpeaking();
  const useDevice = store.get("deviceVoice", false) || !state.nova.neural_voice;
  const parts = useDevice ? [text] : chunks(text);
  if (!useDevice) parts.slice(speaking ? 0 : 1).forEach(p => fetch(ttsUrl(p)).catch(() => {}));
  speakQueue.push(...parts);
  if (!speaking) nextSpeech();
}
function nextSpeech() {
  const text = speakQueue.shift();
  if (!text) {
    speaking = false;
    if (novaState === "speaking") {
      if (awaiting) { setState("thinking"); }       // more is coming (she's still working)
      else { setState("idle"); afterTurn(); }
    }
    return;
  }
  speaking = true; currentText = text; setState("speaking");
  const useDevice = store.get("deviceVoice", false) || !state.nova.neural_voice || !audioEl;
  if (useDevice) return fallbackSpeak(text);
  audioEl.src = ttsUrl(text);
  audioEl.play().catch(() => fallbackSpeak(text));
}
function onSpeechEnd() { nextSpeech(); }
function stopSpeaking() {
  speakQueue = [];
  if (audioEl) { audioEl.pause(); audioEl.removeAttribute("src"); }
  if (window.speechSynthesis) speechSynthesis.cancel();
  if (serverSpeaking || SERVER_VOICE) { post("/api/nova/stop").catch(() => {}); serverSpeaking = false; }
  if (speaking) { speaking = false; setState(awaiting ? "thinking" : "idle"); }
}

function femaleVoice(lang) {
  const voices = speechSynthesis.getVoices();
  const base = (lang || "en").slice(0, 2);
  const pool = voices.filter(v => v.lang && v.lang.toLowerCase().startsWith(base));
  const pref = /female|woman|zira|aria|jenny|ava|emma|sonia|libby|samantha|victoria|karen|moira|tessa|fiona|serena|salma|zariyah|hoda|google uk english female|google us english/i;
  return pool.find(v => pref.test(v.name) && !/male(?!.*female)/i.test(v.name.replace(/female/i, ""))) || pool.find(v => pref.test(v.name)) || pool[0] || null;
}
function fallbackSpeak(text) {
  if (!window.speechSynthesis) { nextSpeech(); return; }
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text.replace(/https?:\/\/\S+/g, "the link"));
  const lang = /[؀-ۿ]/.test(text) ? "ar" : (nset().language || "en-US");
  u.voice = femaleVoice(lang); u.lang = (u.voice && u.voice.lang) || lang;
  u.rate = 1 + (parseInt(nset().rate, 10) || 0) / 100;
  u.pitch = 1 + (parseInt(nset().pitch, 10) || 0) / 40;
  u.onend = u.onerror = () => nextSpeech();
  speechSynthesis.speak(u);
}
if (window.speechSynthesis) speechSynthesis.onvoiceschanged = () => {};

/* ------------------------------------------------------------ settings */
$("#aVoice").addEventListener("change", (e) => store.set("deviceVoice", e.target.value === "device"));
$("#aFx").addEventListener("change", (e) => {
  store.set("voiceFx", e.target.checked);
  if (fxWet) fxWet.gain.value = e.target.checked ? 0.38 : 0;
});
$("#aPreview").addEventListener("click", () => {
  unlockAudio();
  const v = $("#aVoice").value;
  const rate = signed($("#aRate").value, "%"), pitch = signed($("#aPitch").value, "Hz");
  const text = `Hi${$("#aUser").value ? ", " + $("#aUser").value : ""}. I'm ${$("#aName").value || "Nova"}. All systems are running smoothly.`;
  stopSpeaking();
  if (v === "device" || !audioEl) { speaking = true; fallbackSpeak(text); return; }
  speaking = true; setState("speaking");
  audioEl.src = authed(`/api/tts?text=${encodeURIComponent(text)}&voice=${v}&rate=${encodeURIComponent(rate)}&pitch=${encodeURIComponent(pitch)}`);
  audioEl.play().catch((e) => toast("Couldn't play: " + e.message, true));
});
function signed(v, unit) { v = parseInt(v, 10) || 0; return (v >= 0 ? "+" : "") + v + unit; }
// Every setting saves by itself the moment you change it (text boxes when you leave them).
function settingValue(f) {
  const key = f.dataset.save;
  if (key === "alerts") return { battery: $("#alBattery").checked, disk: $("#alDisk").checked, cpu: $("#alCpu").checked, downloads: $("#alDownloads").checked };
  if (key === "rate") return signed(f.value, "%");
  if (key === "pitch") return signed(f.value, "Hz");
  return f.type === "checkbox" ? f.checked : f.value;
}
const SAVED_MSG = { listen_wake: (v) => v ? `Say “Hey ${novaName()}” any time` : `“Hey ${novaName()}” off`, listen_device: () => "Microphone changed" };
$$("#tab-settings [data-save]").forEach(f => f.addEventListener("change", () => {
  const key = f.dataset.save, val = settingValue(f);
  if (key === "voice") { store.set("deviceVoice", val === "device"); if (val === "device") return toast("Using this device's voice"); }
  if (key === "listen_wake") $("#wakeWord").checked = val;
  guard(() => post("/api/nova/settings", { [key]: val }), SAVED_MSG[key] ? SAVED_MSG[key](val) : "Saved");
}));
$("#novaReset").addEventListener("click", () => guard(() => post("/api/nova/reset"), "New conversation"));

/* ------------------------------------------------------------ HUD */
let hudTimer = null, lastStats = null;
function openHud() {
  unlockAudio();
  $("#hudCenter").append($("#novaStage"));
  $("#hud").classList.remove("hidden");
  document.documentElement.classList.add("hud-open");
  if (document.documentElement.requestFullscreen) document.documentElement.requestFullscreen().catch(() => {});
  orbRunning = false; novaTabShown(true);
  hudTick(); hudTimer = setInterval(hudTick, 1000);
  hudWeather(); renderHudSide();
  if (lastStats) hudStats(lastStats);
}
function closeHud() {
  clearInterval(hudTimer);
  $("#tab-nova").prepend($("#novaStage"));
  $("#hud").classList.add("hidden");
  document.documentElement.classList.remove("hud-open");
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  novaTabShown(!$("#tab-nova").classList.contains("hidden"));
}
$("#hudBtn").addEventListener("click", openHud);
$("#hudClose").addEventListener("click", closeHud);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#hud").classList.contains("hidden")) closeHud(); });

function hudTick() {
  const d = new Date();
  $("#hudClock").textContent = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  $("#hudDate").textContent = d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
  if (d.getSeconds() === 0 && d.getMinutes() % 10 === 0) hudWeather();
}
async function hudWeather() {
  try {
    const w = await api("/api/weather");
    $("#hudWeather").replaceChildren(el("div", { class: "hud-temp" }, `${w.temp_c}°`),
      el("div", { class: "hud-sub" }, `${w.desc} · ${w.place}`), el("div", { class: "hud-sub" }, `H ${w.max_c}° · L ${w.min_c}° · rain ${w.rain_chance}%`));
  } catch { $("#hudWeather").textContent = ""; }
}
function gauge(label, pct, text) {
  const p = Math.max(0, Math.min(100, pct || 0));
  return el("div", { class: "gauge" + (p > 85 ? " hot" : ""), style: `--p:${p}` },
    el("div", { class: "gauge-ring" }, el("span", {}, text ?? `${Math.round(p)}%`)), el("small", {}, label));
}
function hudStats(s) {
  lastStats = s;
  if ($("#hud").classList.contains("hidden")) return;
  const g = [gauge("CPU", s.cpu), gauge("Memory", s.ram)];
  if (s.disk != null) g.push(gauge("Disk", s.disk));
  if (s.battery) g.push(gauge(s.battery.plugged ? "Battery ⚡" : "Battery", s.battery.percent));
  const up = Math.floor(s.uptime / 3600);
  g.push(el("div", { class: "hud-sub center" }, `Up ${up >= 24 ? Math.floor(up / 24) + "d " + (up % 24) + "h" : up + "h"}`));
  $("#hudGauges").replaceChildren(...g);
}
function renderHudSide() {
  if (!state || !state.nova || $("#hud").classList.contains("hidden")) return;
  const li = (t) => el("li", {}, t);
  const rem = state.nova.reminders.slice(0, 5).map(r => li(`${r.when_spoken} · ${r.text}`));
  $("#hudReminders").replaceChildren(...(rem.length ? rem : [li("Nothing coming up")]));
  const todo = ((state.nova.lists || {})["to-do"] || []).slice(0, 6).map(li);
  $("#hudTodo").replaceChildren(...(todo.length ? todo : [li("All clear")]));
  const ev = (state.claude_events || []).slice(0, 4).map(e => li(e.title));
  $("#hudClaude").replaceChildren(...(ev.length ? ev : [li("Quiet")]));
}

/* ------------------------------------------------------------ the orb */
const orb = $("#orb");
const octx = orb.getContext("2d");
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
let level = 0, t0 = performance.now();

function novaTabShown(visible) {
  const hudOpen = !$("#hud").classList.contains("hidden");
  if ((visible || hudOpen || MINI) && !orbRunning) { orbRunning = true; requestAnimationFrame(drawOrb); }
  if (visible) { const l = $("#novaChat"); requestAnimationFrame(() => { l.scrollTop = l.scrollHeight; }); }
  if (!visible && !hudOpen && !MINI) orbRunning = false;
}

function sizeOrb() {
  const dpr = Math.min(3, window.devicePixelRatio || 1);
  const css = orb.clientWidth || 230;
  if (orb.width !== Math.round(css * dpr)) { orb.width = orb.height = Math.round(css * dpr); }
  return orb.width;
}

function drawOrb(now) {
  if (!orbRunning) return;
  const W = sizeOrb(), c = W / 2, R = W * 0.3;
  const t = (now - t0) / 1000;
  const cs = getComputedStyle(document.documentElement);
  const A = cs.getPropertyValue("--accent").trim() || "#38d6ff";
  const B2 = cs.getPropertyValue("--accent-2").trim() || "#7b8cff";
  let target = 0.06 + 0.04 * Math.sin(t * 1.6);
  const live = novaState === "speaking" && analyser && speaking && audioEl && !audioEl.paused;
  if (live) {
    analyser.getByteFrequencyData(freq);
    let sum = 0; for (let i = 2; i < 40; i++) sum += freq[i];
    target = Math.min(1, sum / (38 * 160));
  } else if (novaState === "speaking") target = 0.35 + 0.25 * Math.abs(Math.sin(t * 7)) * (0.6 + 0.4 * Math.sin(t * 2.3));
  else if (novaState === "listening") target = 0.25 + 0.15 * Math.sin(t * 5);
  else if (novaState === "thinking") target = 0.18;
  level += (target - level) * 0.2;

  octx.clearRect(0, 0, W, W);
  // glow core
  const g = octx.createRadialGradient(c, c, 0, c, c, R * (1.05 + level * 0.5));
  g.addColorStop(0, "rgba(255,255,255,0.95)");
  g.addColorStop(0.18, A);
  g.addColorStop(0.55, hexA(B2, 0.35));
  g.addColorStop(1, hexA(A, 0));
  octx.fillStyle = g;
  octx.beginPath(); octx.arc(c, c, R * (1.05 + level * 0.5), 0, Math.PI * 2); octx.fill();

  // reactive wave ring
  octx.lineWidth = W * 0.008; octx.strokeStyle = hexA(A, 0.9);
  octx.beginPath();
  const N = 90;
  for (let i = 0; i <= N; i++) {
    const ang = (i / N) * Math.PI * 2;
    let amp = 0;
    if (live) amp = (freq[(i % 45) + 2] || 0) / 255;
    else if (novaState === "speaking") amp = 0.5 + 0.5 * Math.sin(ang * 9 + t * 11) * Math.sin(ang * 3 - t * 4);
    else amp = 0.5 + 0.5 * Math.sin(ang * 6 + t * (novaState === "listening" ? 6 : 2));
    const r = R * 1.22 + amp * R * 0.18 * (0.3 + level);
    const x = c + Math.cos(ang) * r, y = c + Math.sin(ang) * r;
    i ? octx.lineTo(x, y) : octx.moveTo(x, y);
  }
  octx.closePath(); octx.stroke();

  // HUD arcs
  const speed = reduceMotion ? 0 : novaState === "thinking" ? 2.6 : novaState === "listening" ? 1.2 : 0.35;
  arcs(c, R * 1.5, W * 0.006, t * speed, [0.0, 0.9, 1.3, 2.3, 3.2, 4.4, 5.0, 5.8], hexA(A, 0.75));
  arcs(c, R * 1.68, W * 0.004, -t * speed * 0.7, [0.4, 1.9, 2.6, 3.9, 4.7, 6.0], hexA(B2, 0.6));
  // tick ring
  octx.strokeStyle = hexA(A, 0.35); octx.lineWidth = W * 0.003;
  for (let i = 0; i < 60; i++) {
    const ang = i / 60 * Math.PI * 2 + t * speed * 0.15;
    const r1 = R * 1.82, r2 = R * (i % 5 ? 1.87 : 1.93);
    octx.beginPath(); octx.moveTo(c + Math.cos(ang) * r1, c + Math.sin(ang) * r1); octx.lineTo(c + Math.cos(ang) * r2, c + Math.sin(ang) * r2); octx.stroke();
  }
  // listening ripples
  if (novaState === "listening") {
    for (let k = 0; k < 3; k++) {
      const p = ((t * 0.8 + k / 3) % 1);
      octx.strokeStyle = hexA(A, 0.5 * (1 - p)); octx.lineWidth = W * 0.004;
      octx.beginPath(); octx.arc(c, c, R * (1.25 + p * 0.75), 0, Math.PI * 2); octx.stroke();
    }
  }
  // wake word armed: a slow breathing dot at the top
  if (wake && novaState === "idle") {
    octx.fillStyle = hexA(A, 0.4 + 0.4 * Math.abs(Math.sin(t * 1.5)));
    octx.beginPath(); octx.arc(c, c - R * 1.82, W * 0.012, 0, Math.PI * 2); octx.fill();
  }
  requestAnimationFrame(drawOrb);
}
function arcs(c, r, w, rot, cuts, color) {
  octx.strokeStyle = color; octx.lineWidth = w; octx.lineCap = "round";
  for (let i = 0; i < cuts.length; i += 2) {
    octx.beginPath(); octx.arc(c, c, r, cuts[i] + rot, (cuts[i + 1] ?? cuts[i] + 0.5) + rot); octx.stroke();
  }
}
function hexA(hex, a) {
  const h = hex.replace("#", "");
  if (h.length !== 6) return hex;
  return `rgba(${parseInt(h.slice(0, 2), 16)},${parseInt(h.slice(2, 4), 16)},${parseInt(h.slice(4, 6), 16)},${a})`;
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && (MINI || !$("#tab-nova").classList.contains("hidden"))) novaTabShown(true);
});
if (state) novaRender();
if (MINI || !$("#tab-nova").classList.contains("hidden")) novaTabShown(true);
