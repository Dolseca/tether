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
  renderLearned();
  renderPhone();
  renderGame();
  renderDay();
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
    : el("div", { class: "who" }, m.device === "pc" ? "You · PC" : "You · phone",
        MINI ? null : el("button", { class: "fix", title: "She got a word wrong? Fix it and she learns it", onclick: (e) => fixBubble(e.target.closest("li"), m) }, "Fix"));
  const tools = m.steps && m.steps.length ? el("div", { class: "tools" }, m.steps.map(s => el("span", {}, s))) : null;
  return el("li", { class: "bubble " + (m.role === "nova" ? "nova" : "user"), dir: "auto" }, who, el("span", { class: "txt", dir: "auto" }, m.text), tools);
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
  setField("#aLang", "value", a.language || "auto");
  setField("#aLoc", "value", a.location || "");
  setField("#aHotkey", "value", a.hotkey || "");
  const hk = state.nova.hotkey || {};
  $("#aHotkeyHint").textContent = hk.error ? `Not active: ${hk.error}. Try another combination.`
    : hk.ok ? `Press ${hk.combo.toUpperCase()} anywhere on the PC: a chime, then just talk.` : "Off.";
  const ls = a.listen || {};
  setField("#aWakePc", "checked", !!ls.wake);
  setField("#aListenModel", "value", ls.model || "small");
  setField("#aFollow", "checked", ls.follow_up !== false);
  setField("#aHearPc", "checked", a.hear_on_pc !== false);
  $("#aHearPcWrap").classList.toggle("hidden", !(window.TetherAndroid && typeof window.TetherAndroid.record === "function"));
  setField("#aPhoneAlerts", "checked", a.phone_alerts !== "off");
  setField("#aCalls", "checked", a.phone_calls !== false);
  setField("#aGame", "checked", a.game_mode !== false);
  setField("#aGameDnd", "checked", !!a.game_dnd);
  setField("#aGamePower", "checked", !!a.game_power);
  setField("#aLight", "checked", a.light_mode !== false);
  setField("#aActivity", "checked", a.activity !== false);
  setField("#aAnnPhone", "checked", !!a.announce_phone);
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
  // the PC hears both languages by itself; other devices pick one with the عربي switch
  // the phone's own recogniser needs telling which language; the PC's Whisper works it out by itself
  $("#arWrap").classList.toggle("hidden", NOVA_DEVICE === "pc" || (a.language || "auto") !== "auto" || hearOnPC());
  $("#arMic").checked = store.get("arMic", false);
}

function renderListenHint() {
  const l = state.nova.listen || {}, ls = nset().listen || {};
  let t, cls = "";
  if (l.state === "installing") t = `Getting the speech engine ready… ${Math.round((l.progress || 0) * 100)}% (only the first time)`;
  else if (l.state === "loading") t = (l.detail || "Loading the speech model") + "…";
  else if (l.state === "error") { t = l.detail || "The speech engine stopped."; cls = "bad"; }
  else if (l.state === "wake") { t = `Listening. Say “Hey ${novaName()}, …” any time.`; cls = "on"; }
  else if (l.state === "dictating") { t = l.detail || "Dictating."; cls = "on"; }
  else if (["listening", "hearing", "thinking"].includes(l.state)) { t = l.detail || "Listening…"; cls = "on"; }
  else t = (ls.wake ? "Starting…" : "Off. The keyboard shortcut and the mic button still work.")
    + (l.installed ? "" : " The first time, it downloads the speech engine (about 350 MB in all).");
  const turbo = (ls.model || "small") === "turbo";
  if (turbo && l.using && ["wake", "listening", "hearing", "thinking"].includes(l.state)) t += ` (on the ${l.using})`;
  const h = $("#aListenHint");
  h.textContent = t; h.className = "listen-status " + cls;
  // an NVIDIA card makes her hear much better: offer it once the speech engine is in
  $("#aGpu").classList.toggle("hidden", !(l.gpu && (!turbo || l.gpu_error)));
  $("#aGpuText").textContent = turbo && l.gpu_error
    ? `The graphics card didn't start (${l.gpu_error}), so she hears with the processor for now. Updating the NVIDIA driver usually fixes it.`
    : "Let her hear with it: much better at names, accents, Arabic and mixed speech, and quicker. The first time it downloads about 2 GB (NVIDIA's maths library and the speech model).";
  $("#aGpuBtn").classList.toggle("hidden", turbo);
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
    const at = el("input", { type: "time", value: r.at || "", "aria-label": "Start by itself at" });
    const days = el("select", { "aria-label": "Which days" }, ...[["daily", "every day"], ["weekdays", "weekdays"], ["weekends", "weekends"]]
      .map(([v, l]) => el("option", { value: v }, l)));
    days.value = r.days || "daily";
    const app = el("input", { value: r.app || "", placeholder: "When this app or game opens", "aria-label": "Start when this app opens", autocomplete: "off" });
    at.oninput = () => { r.at = at.value; };
    days.onchange = () => { r.days = days.value; };
    app.oninput = () => { r.app = app.value.trim(); };
    const auto = el("div", { class: "auto-row" }, el("span", { class: "hint" }, "Starts by itself:"), at, days, app);
    trig.oninput = () => { r.triggers = trig.value.split(",").map(s => s.trim()).filter(Boolean); };
    steps.oninput = () => { r.steps = steps.value.split("\n").map(s => s.trim()).filter(Boolean); };
    return el("div", { class: "routine" },
      el("div", { class: "row" }, name,
        el("button", { class: "btn small", onclick: () => { unlockAudio(); ask(r.name); } }, "Run"),
        el("button", { class: "btn small danger", "aria-label": "Delete routine", onclick: () => { routinesDraft.splice(i, 1); state.nova.routines = routinesDraft; routinesDraft = null; saveRoutines(); } }, "✕")),
      trig, steps, auto);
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
      if (m.listen.state === "dictating") {
        pcHearing = true; setState("listening"); setCaption("Dictating: say “stop dictation” when you're done");
      } else if (["listening", "hearing"].includes(m.listen.state)) {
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
    case "learned": state.nova.learned = m.learned; renderLearned(); break;
    case "phone": state.phone = m.phone; renderPhone(); break;
    case "game": state.nova.game = m.game; renderGame(); break;
    case "activity": state.activity = m.activity; renderDay(); break;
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

/* ------------------------------------------------------------ what she learned */
function renderLearned() {
  const L = state.nova.learned || { words: [], fixes: [], habits: 0, suggestions: [] };
  // "For you": what you usually ask for around this time, first in the quick buttons
  const chips = $("#novaChips");
  chips.querySelectorAll(".foryou").forEach(b => b.remove());
  const fixed = new Set($$("#novaChips [data-say]").map(b => b.dataset.say.toLowerCase()));
  const sugg = (L.suggestions || []).filter(s => !fixed.has(s.command)).slice(0, 3);
  chips.prepend(...sugg.map(s => el("button", { class: "foryou", "data-say": s.command, title: `You often ask this around now (${s.count}×)` }, s.label)));
  if (MINI) return;
  const words = L.words || [];
  $("#lnWords").replaceChildren(...words.slice().reverse().map(w => el("span", { dir: "auto" }, w,
    el("button", { "aria-label": "Remove " + w, onclick: () => learnOp({ op: "remove_word", word: w }) }, "✕"))));
  const fixes = L.fixes || [];
  $("#lnFixes").replaceChildren(...fixes.slice().reverse().map(f => el("li", { class: "item" },
    el("span", { class: "fix-pair", dir: "ltr" }, el("s", { dir: "auto" }, f.heard), "→", el("b", { dir: "auto" }, f.meant)),
    el("button", { class: "btn small", "aria-label": "Forget this fix", onclick: () => learnOp({ op: "remove_fix", heard: f.heard }) }, "✕"))));
  $("#lnHabits").textContent = L.habits
    ? `She has noted ${L.habits} things you asked for, so the quick buttons offer what you usually do at this time.`
    : "Nothing yet. Use her for a few days and the quick buttons start offering what you usually ask for at that time.";
  $("#lnForget").classList.toggle("hidden", !L.habits);
}
async function learnOp(body, msg) {
  const r = await guard(() => post("/api/learn", body), msg);
  if (r && r.summary) { state.nova.learned = r.summary; renderLearned(); }
  return r;
}
$("#lnWordForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const w = $("#lnWord").value.trim(); if (!w) return;
  learnOp({ op: "add_word", word: w }, `She'll listen for “${w}”`).then(r => { if (r) $("#lnWord").value = ""; });
});
$("#lnFixForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const h = $("#lnHeard").value.trim(), m = $("#lnMeant").value.trim(); if (!h || !m) return;
  learnOp({ op: "add_fix", heard: h, meant: m }, "Learned").then(r => { if (r) { $("#lnHeard").value = ""; $("#lnMeant").value = ""; } });
});
$("#lnForget").addEventListener("click", () => {
  if (confirm("Forget your habits? The quick buttons stop suggesting things until she learns them again.")) learnOp({ op: "forget_habits" }, "Habits forgotten");
});

// "Fix" under something you said: correct the words, she learns what she misheard and does what you meant
function fixBubble(li, m) {
  if (!li || li.querySelector(".fixbox")) return;
  const input = el("input", { value: m.text, dir: "auto", "aria-label": "What you said" });
  const box = el("form", { class: "fixbox" }, input, el("button", { class: "btn small primary" }, "Fix"),
    el("button", { type: "button", class: "btn small", onclick: () => box.remove() }, "✕"));
  box.addEventListener("submit", async (e) => {
    e.preventDefault();
    const after = input.value.trim(); box.remove();
    if (!after || after === m.text) return;
    const r = await guard(() => post("/api/learn", { op: "fix_message", before: m.text, after }));
    if (!r) return;
    if (r.summary) { state.nova.learned = r.summary; renderLearned(); }
    toast(r.learned && r.learned.length ? "Learned: " + r.learned.map(p => `${p.heard} → ${p.meant}`).join(", ") : "Asking again");
    unlockAudio(); ask(after);
  });
  li.append(box); input.focus(); input.select();
}

/* ------------------------------------------------------------ your phone (Sync tab) and the phone link (Settings) */
const IN_PHONE_APP = !!(window.TetherAndroid && typeof window.TetherAndroid.linkState === "function");
function renderPhone() {
  if (MINI) return;
  // inside the phone app: is the link on? (Settings)
  $("#plSetup").classList.toggle("hidden", !IN_PHONE_APP);
  if (IN_PHONE_APP) {
    let ls = {}; try { ls = JSON.parse(window.TetherAndroid.linkState() || "{}"); } catch {}
    const st = $("#plState");
    st.textContent = !ls.enabled ? "Off. Turn on notification access for Tether to link this phone to the PC."
      : ls.connected ? "On. The PC can see your notifications and reach this phone." : "On, connecting to the PC…";
    st.className = "listen-status " + (ls.enabled && ls.connected ? "on" : "");
    $("#plOpen").textContent = ls.enabled ? "Notification access settings" : "Turn on notification access";
    $("#plOpen").classList.toggle("primary", !ls.enabled);
  }
  renderPhoneApps();
  // on the PC (or any other device): the phone, its notifications and controls
  const box = $("#phoneBox");
  box.classList.toggle("hidden", IN_PHONE_APP);
  if (IN_PHONE_APP) return;
  const P = state.phone || { online: false, status: {}, notifs: [] }, st = P.status || {};
  const seen = !!st.t;
  const call = P.call || {};
  $("#callBox").classList.toggle("hidden", !call.key);
  $("#callWho").textContent = call.who || "";
  $("#phoneOnline").textContent = P.online ? "Linked" : seen ? "Not reachable" : "Not linked";
  $("#phoneOnline").classList.toggle("on", !!P.online);
  const parts = [];
  if (typeof st.battery === "number") parts.push(el("span", { class: st.battery <= 15 && !st.charging ? "low" : "" }, `Battery ${st.battery}%${st.charging ? " · charging" : ""}`));
  if (st.ringer) parts.push(el("span", {}, { normal: "Ringer on", vibrate: "Vibrate", silent: "Silent" }[st.ringer] || st.ringer));
  if (st.dnd) parts.push(el("span", {}, "Do not disturb"));
  if (seen && !P.online) parts.push(el("span", { class: "muted" }, "last seen " + ago(st.t)));
  $("#phoneStat").replaceChildren(...parts);
  $("#phoneStat").classList.toggle("hidden", !parts.length);
  $$("#phoneBtns [data-mode]").forEach(b => b.setAttribute("aria-pressed", String(st.ringer === b.dataset.mode)));
  $("#phoneDnd").setAttribute("aria-pressed", String(!!st.dnd));
  $$("#phoneBtns button").forEach(b => { b.disabled = !P.online; });
  $("#phoneHint").textContent = seen ? (P.online ? "" : "The phone hasn't checked in for a minute. It may be off, asleep without internet, or the link was turned off.")
    : "Open the Tether app on your phone, go to Settings → Phone link and turn on notification access. Then your messages show up here and you can reply from the PC.";
  const list = $("#phoneNotifs");
  if (list.contains(document.activeElement)) return;   // don't wipe a reply you're typing
  list.replaceChildren(...(P.notifs || []).slice(0, 15).map(phoneNotif));
}
function phoneNotif(n) {
  const acts = el("div", { class: "n-acts" });
  const li = el("li", { class: "item" },
    el("div", { class: "n-head" }, el("span", {}, n.app), el("b", { dir: "auto" }, n.title), el("span", {}, ago(n.t))),
    acts, el("div", { class: "n-text", dir: "auto" }, n.text));
  if (n.reply) acts.append(el("button", { class: "btn small", onclick: () => {
    if (li.querySelector("form")) return;
    const input = el("input", { placeholder: `Reply to ${n.title || n.app}…`, dir: "auto", autocomplete: "off" });
    const f = el("form", { class: "row" }, input, el("button", { class: "btn small primary" }, "Send"));
    f.addEventListener("submit", (e) => {
      e.preventDefault(); const text = input.value.trim(); if (!text) return;
      guard(() => post("/api/phone/cmd", { op: "reply", key: n.key, text }), "Reply sent").then(r => { if (r) f.remove(); });
    });
    li.append(f); input.focus();
  } }, "Reply"));
  acts.append(el("button", { class: "btn small", "aria-label": "Dismiss on the phone", onclick: () => {
    li.remove(); guard(() => post("/api/phone/cmd", { op: "dismiss", key: n.key }));
  } }, "✕"));
  return li;
}
$("#phoneBtns").addEventListener("click", (e) => {
  const b = e.target.closest("[data-ph]"); if (!b) return;
  const op = b.dataset.ph, st = (state.phone || {}).status || {};
  if (op === "ringer") return guard(() => post("/api/phone/cmd", { op, mode: b.dataset.mode }), "Sent to the phone");
  if (op === "dnd") return guard(() => post("/api/phone/cmd", { op, on: !st.dnd }), st.dnd ? "Do not disturb off" : "Do not disturb on");
  if (op === "ring") {
    if (b.dataset.ringing) { delete b.dataset.ringing; b.textContent = "Find it"; return guard(() => post("/api/phone/cmd", { op: "stop_ring" }), "Stopped"); }
    b.dataset.ringing = "1"; b.textContent = "Stop ringing";
    setTimeout(() => { delete b.dataset.ringing; b.textContent = "Find it"; }, 30000);
    return guard(() => post("/api/phone/cmd", { op }), "Your phone is ringing");
  }
  if (op === "open") {
    const url = prompt("Link to open on the phone:", "https://");
    if (url && /^https?:\/\/\S+\.\S+/.test(url.trim())) guard(() => post("/api/phone/cmd", { op, url: url.trim() }), "Sent: tap the notification on the phone");
  }
});
$("#callDecline").addEventListener("click", () => guard(() => post("/api/phone/cmd", { op: "call", action: "decline" }), "Declined"));
$("#callAnswer").addEventListener("click", () => guard(() => post("/api/phone/cmd", { op: "call", action: "answer" }), "Answered on your phone"));

// Which phone apps she reads (Settings > Phone link). Until you pick, it's the messaging apps.
const MSG_APP = /whatsapp|telegram|messag|messenger|signal|sms|mms|discord|instagram|snapchat|viber|slack|teams|thoughtcrime/i;
let paAll = false;
function pickedApps() {
  const p = nset().phone_apps;
  if (Array.isArray(p)) return new Set(p);
  return new Set(((state.phone || {}).apps || []).filter(a => MSG_APP.test(a.pkg)).map(a => a.pkg));
}
function renderPhoneApps() {
  const list = $("#paList");
  if (MINI) return;
  const apps = ((state.phone || {}).apps || []).slice(), picked = pickedApps();
  for (const pkg of picked) if (!apps.some(a => a.pkg === pkg)) apps.push({ pkg, app: pkg.split(".").pop() });
  $("#paHint").textContent = apps.length
    ? `${picked.size} app${picked.size === 1 ? "" : "s"} picked. Only these apps' notifications go to the PC: she can read them, tell you, and reply where the app allows it.`
    : "Turn on the phone link in the Tether phone app (Settings, Phone link) and your phone's apps show up here to pick from.";
  if (list.contains(document.activeElement)) return;   // you're ticking boxes: don't move them under your finger
  const q = $("#paSearch").value.trim().toLowerCase();
  let shown = apps.filter(a => q ? (a.app + " " + a.pkg).toLowerCase().includes(q) : (paAll || picked.has(a.pkg) || MSG_APP.test(a.pkg)));
  shown.sort((x, y) => (picked.has(y.pkg) - picked.has(x.pkg)) || x.app.localeCompare(y.app));
  list.replaceChildren(...shown.map(a => {
    const box = el("input", { type: "checkbox", checked: picked.has(a.pkg), "aria-label": a.app });
    box.addEventListener("change", () => {
      const now = pickedApps();
      if (box.checked) now.add(a.pkg); else now.delete(a.pkg);
      guard(() => post("/api/nova/settings", { phone_apps: [...now] }), box.checked ? `She'll read ${a.app}` : `${a.app} stays on the phone`);
    });
    return el("li", {}, el("label", { class: "check" }, box, el("span", { dir: "auto" }, a.app)));
  }));
  $("#paSearch").classList.toggle("hidden", apps.length < 12);
  $("#paMore").classList.toggle("hidden", !apps.length || !!q);
  $("#paMore").textContent = paAll ? "Show picked apps only" : `Show all ${apps.length} apps`;
}
$("#paSearch").addEventListener("input", renderPhoneApps);
$("#paMore").addEventListener("click", () => { paAll = !paAll; renderPhoneApps(); });

/* ------------------------------------------------------------ game mode chip, your day (PC tab) */
function renderGame() {
  const g = (state.nova || {}).game || {};
  $("#gameChip").classList.toggle("hidden", !(g.name || g.since));
  $("#gameChipText").textContent = g.name ? "· " + g.name : "";
  $("#gameChip").title = g.name ? `Game mode: ${g.name}. Alerts wait until you stop playing.` : "";
}
function fmtMin(secs) {
  const m = Math.round(secs / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
}
function renderDay() {
  if (MINI) return;
  const d = state.activity || { total: 0, apps: [], games: [] };
  const games = new Set((d.games || []).map(g => g[0]));
  const max = Math.max(1, ...(d.apps || []).map(a => a[1]));
  $("#dayTotal").textContent = d.total
    ? `${fmtMin(d.total)} at the PC today${d.first ? ", since " + d.first : ""}` + (d.playing && d.playing.name ? ` · playing ${d.playing.name}` : "")
    : (nset().activity === false ? "Off in Settings (Gaming and speed)." : "Nothing yet today. It counts the app in front while you're at the PC.");
  $("#dayApps").replaceChildren(...(d.apps || []).map(([name, secs]) => el("li", { class: games.has(name) ? "game" : "" },
    el("span", { class: "n", dir: "auto" }, name), el("span", { class: "v" }, fmtMin(secs)),
    el("i", { style: `width:${Math.max(2, Math.round(secs / max * 100))}%` }))));
  $("#dayForget").classList.toggle("hidden", !d.total);
}
$("#dayForget").addEventListener("click", () => {
  if (confirm("Forget which apps you used (the last 14 days)?")) guard(() => api("/api/activity", { method: "DELETE" }), "Forgotten");
});

$("#aGpuBtn").addEventListener("click", () => guard(() => post("/api/nova/settings", { listen_model: "turbo" }), "Getting the graphics card ready…"));
$("#plOpen").addEventListener("click", () => { if (IN_PHONE_APP) window.TetherAndroid.openLinkSettings(); });
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && IN_PHONE_APP && state) renderPhone(); });

/* ------------------------------------------------------------ hearing on the PC (inside the phone app) */
function hearOnPC() {
  const n = state.nova || {};
  return !!(window.TetherAndroid && typeof window.TetherAndroid.record === "function"
    && (n.settings || {}).hear_on_pc !== false && (n.listen || {}).installed);
}
window.__tetherHearOnPC = hearOnPC;
window.__tetherHearing = () => { setCaption("Hearing it on your PC…"); $("#novaSteps").textContent = ""; };
window.__tetherLevel = (v) => { micLevel = Math.max(micLevel * 0.6, +v || 0); micLevelAt = performance.now(); };
let micLevel = 0, micLevelAt = 0;

/* ------------------------------------------------------------ asking */
async function ask(text, spoken = false) {
  text = text.trim(); if (!text) return;
  stopSpeaking();
  setCaption("“" + text + "”");
  awaiting = true;
  setState("thinking"); $("#novaSteps").textContent = "Thinking";
  try { await post("/api/nova", { text, device: NOVA_DEVICE, origin: NOVA_ORIGIN, speak: SERVER_VOICE ? "pc" : "", spoken }); }
  catch (e) { awaiting = false; setState("idle"); $("#novaSteps").textContent = ""; toast(e.message, true); }
}

$("#novaForm").addEventListener("submit", (e) => {
  e.preventDefault(); unlockAudio();
  const t = $("#novaInput").value; $("#novaInput").value = ""; ask(t);
});
$("#novaChips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-say]"); if (!b) return;
  unlockAudio(); ask(b.dataset.say);
});
$("#arMic").addEventListener("change", (e) => { store.set("arMic", e.target.checked); toast(e.target.checked ? "اتكلم عربي، سامعاك" : "Listening in English"); });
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
    recog.lang = srLang();
    recog.interimResults = true;
    recog.maxAlternatives = 1;
    heardFinal = false;
    recog.onstart = () => { setState("listening"); setCaption("Listening…"); $("#novaSteps").textContent = ""; };
    recog.onresult = (e) => {
      let interim = "", final = "";
      for (const r of e.results) (r.isFinal ? (final += r[0].transcript) : (interim += r[0].transcript));
      setCaption("“" + (final || interim) + "”");
      if (final && !heardFinal) { heardFinal = true; recog.stop(); ask(final, true); }
    };
    recog.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") toast("Microphone blocked. Allow it in the browser's site settings.", true);
      else if (e.error === "no-match") setCaption("I didn't catch that. Try again?");
      else if (e.error === "network") toast("Couldn't reach your PC to hear that.", true);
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
    w.lang = srLang();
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
        if (cmd.length > 2) { w.onend = () => { wake = null; ask(cmd, true); }; try { w.abort(); } catch {} }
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
// The phone's own speech recognition hears one language at a time: with "English + Arabic", the عربي switch picks it.
function srLang() {
  const l = nset().language || "auto";
  return l === "auto" ? (store.get("arMic", false) ? "ar-EG" : "en-US") : l;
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
  const lang = /[؀-ۿ]/.test(text) ? "ar" : srLang();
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
  if (key === "phone_alerts") return f.checked ? "all" : "off";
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
  $("#tab-nova .nova-main").prepend($("#novaStage"));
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
  if (s.gpu) g.push(gauge(`GPU ${s.gpu.temp}°`, s.gpu.load));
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

// Light on the battery: colours are read once (not every frame), and while she's idle the orb draws 12 times a
// second instead of 60 (with reduced motion: not at all until something happens).
let orbColors = null, orbColorsAt = 0, orbLastDraw = 0;
function colors(now) {
  if (!orbColors || now - orbColorsAt > 3000) {
    const cs = getComputedStyle(document.documentElement);
    orbColors = { A: cs.getPropertyValue("--accent").trim() || "#ff6b2b", P: cs.getPropertyValue("--panel-2").trim() || "#232323",
      M: cs.getPropertyValue("--muted").trim() || "#9a9a9a" };
    orbColorsAt = now;
  }
  return orbColors;
}
function drawOrb(now) {
  if (!orbRunning) return;
  if (novaState === "idle" && Math.abs(level - 0.06) < 0.05) {
    if (now - orbLastDraw < (reduceMotion ? 1e9 : 83)) { requestAnimationFrame(drawOrb); return; }
  }
  orbLastDraw = now;
  const W = sizeOrb(), c = W / 2, R = W * 0.27;
  const t = (now - t0) / 1000;
  const { A, P, M } = colors(now);
  let target = 0.06 + 0.04 * Math.sin(t * 1.6);
  const live = novaState === "speaking" && analyser && speaking && audioEl && !audioEl.paused;
  if (live) {
    analyser.getByteFrequencyData(freq);
    let sum = 0; for (let i = 2; i < 40; i++) sum += freq[i];
    target = Math.min(1, sum / (38 * 160));
  } else if (novaState === "speaking") target = 0.35 + 0.25 * Math.abs(Math.sin(t * 7)) * (0.6 + 0.4 * Math.sin(t * 2.3));
  else if (novaState === "listening" && now - micLevelAt < 300) target = 0.15 + Math.min(0.85, micLevel * 2.2);   // your voice, live
  else if (novaState === "listening") target = 0.25 + 0.15 * Math.sin(t * 5);
  else if (novaState === "thinking") target = 0.18;
  level += (target - level) * 0.2;

  octx.clearRect(0, 0, W, W);
  const active = novaState !== "idle";
  // a plain disc with a solid dot that grows with her voice
  octx.fillStyle = P;
  octx.beginPath(); octx.arc(c, c, R * 1.08, 0, Math.PI * 2); octx.fill();
  octx.fillStyle = active ? A : M;
  octx.beginPath(); octx.arc(c, c, R * (0.3 + level * 0.32), 0, Math.PI * 2); octx.fill();

  // a ring of bars: her voice when she speaks, a slow wave when she listens, a moving sweep when she thinks
  const N = 72, inner = R * 1.32;
  octx.lineCap = "round"; octx.lineWidth = Math.max(2, W * 0.011);
  for (let i = 0; i < N; i++) {
    const ang = (i / N) * Math.PI * 2 - Math.PI / 2;
    let amp, alpha = 0.9, color = A;
    if (live) amp = (freq[(i % 36) + 2] || 0) / 255;
    else if (novaState === "speaking") amp = 0.35 + 0.35 * Math.abs(Math.sin(i * 0.7 + t * 9));
    else if (novaState === "listening" && now - micLevelAt < 300) amp = 0.12 + level * (0.6 + 0.4 * Math.sin(i * 0.9 + t * 8));
    else if (novaState === "listening") amp = 0.3 + 0.25 * Math.sin(i * 0.5 + t * 6);
    else if (novaState === "thinking") {
      const d = ((i / N - (t * 0.6) % 1) + 1) % 1;            // distance behind the sweep
      amp = 0.15; alpha = Math.max(0.15, 1 - d * 3);
    } else { amp = 0.06 + 0.04 * Math.sin(i * 0.35 + t * 1.2); color = M; alpha = 0.55; }
    const len = R * (0.06 + amp * 0.42);
    octx.strokeStyle = hexA(color, alpha);
    octx.beginPath();
    octx.moveTo(c + Math.cos(ang) * inner, c + Math.sin(ang) * inner);
    octx.lineTo(c + Math.cos(ang) * (inner + len), c + Math.sin(ang) * (inner + len));
    octx.stroke();
  }
  requestAnimationFrame(drawOrb);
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
