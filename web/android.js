/* Inside the Tether phone app (Android) the page talks to the phone through window.TetherAndroid.
   This file turns that bridge into the normal web APIs the rest of the app already uses:
   SpeechRecognition (Android's own speech recogniser), navigator.clipboard, and notifications.
   In a normal browser it does nothing. */
"use strict";
(function () {
  const A = window.TetherAndroid;
  if (!A) return;
  document.documentElement.classList.add("android-app");

  /* ---- clipboard ---- */
  try {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        readText: async () => A.readClip() || "",
        writeText: async (t) => { A.writeClip(String(t)); },
      },
    });
  } catch {}

  /* ---- speech: a SpeechRecognition look-alike backed by android.speech.SpeechRecognizer ---- */
  let current = null;   // only one recogniser at a time
  window.__tetherSR = {
    start() { current && current.onstart && current.onstart(); },
    result(text, final) {
      if (!current) return;
      const alt = { transcript: text, confidence: 1 };
      const res = [alt]; res.isFinal = !!final;
      const results = [res];
      current.onresult && current.onresult({ resultIndex: 0, results });
    },
    error(code) {
      // the PC's speech engine is busy setting up: hear this one with the phone's own recogniser instead
      if (code === "pc-busy" && current && current._pc) { current._pc = false; current._fallback = true; return; }
      current && current.onerror && current.onerror({ error: code });
    },
    end() {
      const r = current;
      if (!r) return;
      if (r._fallback) { r._fallback = false; A.listen(r.lang || "en-US", !!r.interimResults); return; }
      if (r.continuous && !r._stopped) { A.listen(r.lang || "en-US", true); return; }   // keep listening (wake word)
      current = null;
      r.onend && r.onend();
    },
  };
  class AndroidSpeech {
    constructor() { this.lang = "en-US"; this.interimResults = false; this.continuous = false; this.maxAlternatives = 1; this._stopped = false; }
    start() {
      if (current && current !== this) { try { current.abort(); } catch {} }
      current = this; this._stopped = false;
      // one request (the mic button, after "Hey Nova"): the PC's Whisper hears it, English or Arabic
      this._pc = !this.continuous && typeof A.record === "function" && !!(window.__tetherHearOnPC && window.__tetherHearOnPC());
      if (this._pc) A.record();
      else A.listen(this.lang || "en-US", !!this.interimResults);
    }
    stop() { this._stopped = true; if (this._pc) A.stopRecording(); else A.stopListening(); }
    abort() {
      this._stopped = true;
      if (this._pc) A.cancelRecording(); else A.cancelListening();
      if (current === this) { current = null; setTimeout(() => this.onend && this.onend(), 0); }
    }
  }
  window.SpeechRecognition = AndroidSpeech;
  window.webkitSpeechRecognition = AndroidSpeech;

  /* ---- notifications while the app is in the background ---- */
  window.tetherNotify = (title, text) => { try { A.notify(String(title || "Tether"), String(text || "")); } catch {} };

  /* ---- Android back button: close the HUD, then go back to the first tab, then leave the app ---- */
  window.onNativeBack = () => {
    const hud = document.getElementById("hud");
    if (hud && !hud.classList.contains("hidden")) { document.getElementById("hudClose").click(); return true; }
    const first = document.querySelector(".bottom button");
    const active = document.querySelector(".bottom button.active");
    if (first && active && first !== active) { first.click(); return true; }
    return false;
  };

  /* ---- this phone app's own updates (from GitHub, like the PC) ---- */
  const said = { downloading: "Downloading the new Tether app…", installing: "Installing the new Tether app…",
                 failed: "Couldn't update the Tether app. It will try again later.", current: "The Tether app is up to date." };
  let manual = false;
  window.onAppUpdate = (st) => {
    if (typeof toast !== "function") return;
    if (st === "downloading" || st === "installing" || st === "failed" || (manual && st === "current")) toast(said[st], st === "failed");
    if (st !== "checking" && st !== "downloading") manual = false;
  };
  document.addEventListener("DOMContentLoaded", () => {
    const line = document.getElementById("versionLine");
    if (!line) return;
    const p = document.createElement("p");
    p.className = "hint center";
    p.innerHTML = `Phone app ${A.appVersion()} · <a href="#" id="appUpdBtn">check for an app update</a>`;
    line.after(p);
    document.getElementById("appUpdBtn").addEventListener("click", (e) => { e.preventDefault(); manual = true; A.checkAppUpdate(); });
  });
})();
