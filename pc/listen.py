"""Nova hears you on the PC, in the background: "Hey Nova, open rdr2".

- Always-on wake word ("Hey Nova", or whatever she's called) without any window open.
- Speech to text with Whisper on this PC (faster-whisper, int8 on the CPU): far more accurate than the
  browser's recogniser, works offline, and is primed with the names of your apps and games.
- The hotkey and the PC app's mic button use it too. After a reply that asks you something, she keeps
  listening for a few seconds so you can just answer.

The speech engine (~110 MB) isn't in the app download: it's fetched once from the GitHub release
(Tether-Voice.zip) into the data folder the first time it's needed, and the Whisper models are fetched
from Hugging Face the same way.
"""
import asyncio
import collections
import difflib
import json
import math
import os
import queue
import re
import site
import struct
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import config
import learn

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

PACK_ID = "1"                       # bump when the voice pack's contents change
PACK_DIR = config.DATA_DIR / "voice-pack"
# TETHER_MODELS lets test runs (which use their own TETHER_DATA) share one copy of the speech models
# instead of downloading hundreds of MB into every test folder. TETHER_NO_DOWNLOAD=1 refuses any download.
MODELS_DIR = Path(os.environ["TETHER_MODELS"]) if os.environ.get("TETHER_MODELS") else config.DATA_DIR / "whisper"
NO_DOWNLOAD = os.environ.get("TETHER_NO_DOWNLOAD") == "1"
SOUNDS_DIR = config.DATA_DIR / "sounds"
RATE = 16000
CHUNK = 512                          # 32 ms, what the Silero VAD wants
MODELS = {"base": "Fast", "small": "Accurate", "medium": "Most accurate (slower)",
          "turbo": "Best: large-v3-turbo on the graphics card (NVIDIA)"}
GPU_DIR = config.DATA_DIR / "gpu"
CUBLAS = ("nvidia-cublas-cu12", "12.4.5.8")   # NVIDIA's own package on PyPI; only its two DLLs are kept
CUBLAS_DLLS = ("cublas64_12.dll", "cublasLt64_12.dll")
SURE = -0.4                          # quick-model confidence above which its words are used as they are
ARABIC = re.compile("[؀-ۿ]")

np = None  # imported once the voice pack is ready


# ------------------------------------------------------------------ the voice pack
def _pack_site() -> Path:
    return PACK_DIR / "site-packages"


def pack_ready() -> bool:
    try:
        return json.loads((PACK_DIR / "pack.json").read_text("utf-8")).get("id") == PACK_ID and (_pack_site() / "faster_whisper").is_dir()
    except Exception:
        return False


def _importable() -> bool:
    try:
        import faster_whisper  # noqa: F401
        import sounddevice  # noqa: F401
        return True
    except Exception:
        return False


def activate_pack() -> bool:
    """Puts the voice pack on sys.path. True if faster-whisper and sounddevice can be imported."""
    global np
    if _importable():
        import numpy
        np = numpy
        return True
    if pack_ready():
        sp = str(_pack_site())
        if sp not in sys.path:
            site.addsitedir(sp)  # appended after the app's own packages, and runs .pth files
        if hasattr(os, "add_dll_directory"):
            for sub in ("ctranslate2", "av.libs", "numpy.libs", "_sounddevice_data/portaudio-binaries", "onnxruntime/capi"):
                d = _pack_site() / sub
                if d.is_dir():
                    try:
                        os.add_dll_directory(str(d))
                    except OSError:
                        pass
        if _importable():
            import numpy
            np = numpy
            return True
    return False


def download_pack(repo: str, progress) -> None:
    """Fetches Tether-Voice.zip from the latest GitHub release and unpacks it into the data folder."""
    if NO_DOWNLOAD:
        raise RuntimeError("the voice pack isn't installed and TETHER_NO_DOWNLOAD=1 forbids downloading it")
    url = f"https://github.com/{repo}/releases/latest/download/Tether-Voice.zip"
    PACK_DIR.parent.mkdir(parents=True, exist_ok=True)
    part = PACK_DIR.parent / "voice-pack.zip.part"
    req = urllib.request.Request(url, headers={"User-Agent": "Tether"})
    with urllib.request.urlopen(req, timeout=60) as r:
        if not r.geturl().startswith(("https://github.com/", "https://objects.githubusercontent.com/",
                                      "https://release-assets.githubusercontent.com/")):
            raise RuntimeError("unexpected download address")
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        with open(part, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if total:
                    progress(done / total)
    tmp = PACK_DIR.with_name("voice-pack.new")
    if tmp.exists():
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(part) as z:
        for n in z.namelist():  # no absolute paths or ../ tricks
            if n.startswith(("/", "\\")) or ".." in Path(n).parts:
                raise RuntimeError("bad voice pack")
        z.extractall(tmp)
    part.unlink(missing_ok=True)
    if not (tmp / "site-packages" / "faster_whisper").is_dir():
        raise RuntimeError("the voice pack is incomplete")
    (tmp / "pack.json").write_text(json.dumps({"id": PACK_ID, "t": time.time()}), "utf-8")
    if PACK_DIR.exists():
        import shutil
        old = PACK_DIR.with_name("voice-pack.old")
        shutil.rmtree(old, ignore_errors=True)
        try:
            PACK_DIR.rename(old)
            shutil.rmtree(old, ignore_errors=True)
        except OSError:
            shutil.rmtree(PACK_DIR, ignore_errors=True)
    tmp.rename(PACK_DIR)


# ------------------------------------------------------------------ the graphics card (optional)
def has_nvidia() -> bool:
    """An NVIDIA graphics card that the speech engine can use."""
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def gpu_ready() -> bool:
    return all((GPU_DIR / d).is_file() for d in CUBLAS_DLLS)


def activate_gpu() -> bool:
    if not gpu_ready():
        return False
    d = str(GPU_DIR)
    if d not in os.environ.get("PATH", ""):
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
    try:
        os.add_dll_directory(d)
    except (OSError, AttributeError):
        pass
    return True


def download_gpu(progress) -> None:
    """Fetches NVIDIA's cuBLAS (about 400 MB, once) from PyPI, checks its hash and keeps only the two DLLs."""
    import hashlib
    name, ver = CUBLAS
    meta = json.loads(urllib.request.urlopen(urllib.request.Request(
        f"https://pypi.org/pypi/{name}/{ver}/json", headers={"User-Agent": "Tether"}), timeout=30).read())
    f = next(x for x in meta["urls"] if x["filename"].endswith("win_amd64.whl"))
    if not f["url"].startswith("https://files.pythonhosted.org/"):
        raise RuntimeError("unexpected download address")
    GPU_DIR.mkdir(parents=True, exist_ok=True)
    part = GPU_DIR / "cublas.whl.part"
    h = hashlib.sha256()
    with urllib.request.urlopen(urllib.request.Request(f["url"], headers={"User-Agent": "Tether"}), timeout=60) as r:
        total, done = int(r.headers.get("Content-Length") or f["size"]), 0
        with open(part, "wb") as out:
            while chunk := r.read(1 << 20):
                out.write(chunk)
                h.update(chunk)
                done += len(chunk)
                progress(done / total)
    if h.hexdigest() != f["digests"]["sha256"]:
        part.unlink(missing_ok=True)
        raise RuntimeError("the graphics card files didn't download correctly")
    with zipfile.ZipFile(part) as z:
        for n in z.namelist():
            base = n.rsplit("/", 1)[-1]
            if base in CUBLAS_DLLS:
                (GPU_DIR / (base + ".new")).write_bytes(z.read(n))
    part.unlink(missing_ok=True)
    for d in CUBLAS_DLLS:
        (GPU_DIR / (d + ".new")).replace(GPU_DIR / d)


def clean_audio(audio):
    """Cuts hum and rumble below ~70 Hz and brings quiet speech up to a level Whisper hears well."""
    if audio is None or len(audio) < 1600:
        return audio
    a = audio.astype("float32") - float(np.mean(audio))
    spec = np.fft.rfft(a)
    hz = np.fft.rfftfreq(len(a), 1 / RATE)
    spec *= np.clip((hz - 40) / 40, 0, 1)          # 0 below 40 Hz, full above 80 Hz
    a = np.fft.irfft(spec, n=len(a)).astype("float32")
    peak = float(np.max(np.abs(a))) or 1.0
    rms = float(np.sqrt(np.mean(a ** 2))) or 1e-6
    gain = min(0.9 / peak, 0.08 / rms, 12.0)       # never clip, never boost noise more than 12x
    return a * gain if gain > 1.0 else a


# ------------------------------------------------------------------ sounds
def _tone_wav(path: Path, notes) -> None:
    rate, frames = 22050, bytearray()
    for freq, ms in notes:
        n = int(rate * ms / 1000)
        for i in range(n):
            env = min(1.0, i / (rate * 0.006), (n - i) / (rate * 0.03))
            v = 0.32 * env * (math.sin(2 * math.pi * freq * i / rate) + 0.25 * math.sin(4 * math.pi * freq * i / rate))
            frames += struct.pack("<h", int(max(-1, min(1, v)) * 32767))
    hdr = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(frames), b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16,
                      b"data", len(frames))
    path.write_bytes(hdr + bytes(frames))


def chime(kind: str = "wake") -> None:
    try:
        import winsound
        SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
        p = SOUNDS_DIR / f"{kind}-v1.wav"
        if not p.exists():
            _tone_wav(p, {"wake": [(740, 70), (988, 110)], "done": [(988, 60), (740, 90)],
                          "error": [(330, 140)]}[kind])
        winsound.PlaySound(str(p), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass


# ------------------------------------------------------------------ voice activity (Silero, streaming)
class VAD:
    def __init__(self):
        import onnxruntime
        from faster_whisper.utils import get_assets_path
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self.sess = onnxruntime.InferenceSession(os.path.join(get_assets_path(), "silero_vad_v6.onnx"),
                                                 providers=["CPUExecutionProvider"], sess_options=opts)
        self.reset()

    def reset(self):
        self.h = np.zeros((1, 1, 128), dtype="float32")
        self.c = np.zeros((1, 1, 128), dtype="float32")
        self.ctx = np.zeros(64, dtype="float32")

    def __call__(self, chunk) -> float:
        x = np.concatenate([self.ctx, chunk])[None, :].astype("float32")
        self.ctx = chunk[-64:]
        out, self.h, self.c = self.sess.run(None, {"input": x, "h": self.h, "c": self.c})
        return float(out.reshape(-1)[0])


# ------------------------------------------------------------------ the listener
class Listener:
    """Runs in its own thread. `server` is the Tether object (cfg, loop, nova, broadcast)."""

    def __init__(self, server):
        self.T = server
        self.state = "off"        # off | installing | loading | wake | listening | hearing | dictating | error
        self.detail = ""
        self.progress = 0.0
        self.thread = None
        self.stop_ev = threading.Event()
        self.want_command = threading.Event()   # hotkey / mic button / follow-up
        self.followup = False
        self.audio = queue.Queue(maxsize=600)
        self.models = {}
        self.last_used = time.time()
        self.vocab = ""
        self.vocab_t = 0.0
        self.heard = ""
        self.lang = "en"           # language of the last thing you said
        self.recent = collections.deque(maxlen=8)   # what she heard lately, shown in Settings
        self.devices = []
        self.tx_lock = threading.Lock()
        self.load_lock = threading.RLock()  # the listener thread and a phone request may both want the models
        # (tx_lock: one transcription at a time; the PC mic and the phone share the models)
        self.dictating = False             # "type what I say": everything heard is typed into the focused window
        self.dict_last = 0.0
        self.dict_prev = ""                # the last piece typed, for "scratch that"
        self.quiet_until = 0.0
        self.using = ""                    # "graphics card" / "processor", shown in Settings
        self.gpu_error = ""
        self._nvidia = None

    # ---------------------------------------------------------- settings
    def cfg(self) -> dict:
        return self.T.cfg["assistant"].setdefault("listen", {})

    def wake_on(self) -> bool:
        return bool(self.cfg().get("wake"))

    def public(self) -> dict:
        c = self.cfg()
        return {"state": self.state, "detail": self.detail, "progress": round(self.progress, 2),
                "wake": bool(c.get("wake")), "model": c.get("model", "small"), "follow_up": c.get("follow_up", True),
                "installed": pack_ready() or _importable(), "models": MODELS, "heard": self.heard,
                "recent": list(self.recent), "devices": self.devices, "device": c.get("device", ""),
                "gpu": self.nvidia(), "gpu_ready": gpu_ready(), "using": self.using, "gpu_error": self.gpu_error}

    def nvidia(self) -> bool:
        if self._nvidia is None and (pack_ready() or _importable()):
            activate_pack()
            self._nvidia = has_nvidia()
        return bool(self._nvidia)

    def _note(self, text: str, woke: bool):
        """Remember what she heard (shown in Settings, so you can see the microphone works)."""
        self.recent.appendleft({"t": time.strftime("%H:%M:%S"), "text": text[:120], "woke": woke})
        self._emit({"type": "listen", "listen": self.public()})

    def _set(self, state: str, detail: str = "", progress: float = None):
        self.state, self.detail = state, detail
        if progress is not None:
            self.progress = progress
        self._emit({"type": "listen", "listen": self.public()})

    def _emit(self, msg: dict):
        try:
            asyncio.run_coroutine_threadsafe(self.T.broadcast(msg), self.T.loop)
        except Exception:
            pass

    # ---------------------------------------------------------- control (any thread)
    def apply(self):
        """Start or stop the background thread to match the settings."""
        if self.wake_on():
            self._ensure_thread()
        elif self.thread and self.thread.is_alive() and not self.want_command.is_set():
            self.stop_ev.set()

    def listen_once(self) -> str:
        """Hotkey / mic button: chime and take one command. Returns 'ok' or 'installing'."""
        if self.dictating:  # the hotkey also ends dictation
            self.stop_dictation()
            return "ok"
        self.followup = False
        self.want_command.set()
        self._ensure_thread()
        return "ok" if self.state in ("wake", "listening", "hearing", "loading", "off") else self.state

    def _ensure_thread(self):
        if self.thread and self.thread.is_alive():
            self.stop_ev.clear()
            return
        self.stop_ev.clear()
        self.thread = threading.Thread(target=self._run, name="nova-listen", daemon=True)
        self.thread.start()

    def install(self):
        """Fetch and load the speech engine in the background (no listening yet)."""
        self._ensure_thread()

    def restart(self):
        """Settings changed (model, language, wake word): reload and start again if needed."""
        self.stop_ev.set()
        if self.thread:
            self.thread.join(timeout=5)
        self.models.clear()
        self.gpu_error = ""
        self.stop_ev.clear()
        if self.wake_on():
            self._ensure_thread()
        else:
            self._set("off")

    def stop(self):
        self.stop_ev.set()

    # ---------------------------------------------------------- setup
    def _prepare(self) -> bool:
        if not activate_pack():
            self._set("installing", "Downloading the speech engine (about 110 MB, once)", 0.0)
            last = [0.0]

            def prog(p):
                if p - last[0] >= 0.02:
                    last[0] = p
                    self._set("installing", "Downloading the speech engine (about 110 MB, once)", p)
            download_pack(self.T.cfg["update"]["repo"], prog)
            if not activate_pack():
                raise RuntimeError("the speech engine didn't load after downloading")
        self._load_models()
        self._list_devices()
        return True

    def _list_devices(self):
        try:
            import sounddevice as sd
            apis = sd.query_hostapis()
            mme = next((i for i, a in enumerate(apis) if "MME" in a["name"]), None)
            names = []
            for d in sd.query_devices():
                if d["max_input_channels"] > 0 and (mme is None or d["hostapi"] == mme):
                    n = d["name"].strip()
                    if n and n not in names and "Sound Mapper" not in n:
                        names.append(n)
            self.devices = names
        except Exception as e:
            print(f"[listen] devices: {e}")

    def _device(self):
        """The microphone chosen in Settings (by name), or None for the Windows default."""
        want = (self.cfg().get("device") or "").strip()
        if not want:
            return None
        import sounddevice as sd
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and d["name"].strip() == want:
                return i
        return None

    def _model_names(self):
        """(wake model, command model, language). language "auto" = English and Arabic, told apart per sentence."""
        code = self.T.cfg["assistant"].get("language") or "en-US"
        lang = "auto" if code == "auto" else code.split("-")[0].lower()
        size = self.cfg().get("model", "small")
        size = size if size in MODELS else "small"
        if size == "turbo" and not self.gpu_error:
            return ("large-v3-turbo", "large-v3-turbo", lang)   # one strong model hears everything
        if size == "turbo":
            size = "small"     # the graphics card didn't work: the best the processor does quickly
        en = lang == "en"
        # "auto": the English-only quick model hears "Hey Nova" best; a small multilingual one tells the languages apart
        return (("base.en" if en or lang == "auto" else "base"), (f"{size}.en" if en else size), lang)

    def _language(self, audio) -> str:
        """The language of this audio: the configured one, or English vs Arabic when both are on."""
        _, _, lang = self._model_names()
        if lang != "auto":
            return lang
        try:
            with self.tx_lock:
                _l, _p, probs = self.models["lid"][1].detect_language(audio=clean_audio(audio))
            probs = dict(probs)
            return "ar" if probs.get("ar", 0) > probs.get("en", 0) else "en"
        except Exception as e:
            print(f"[listen] language: {e}")
            return "en"

    def _load_models(self):
        with self.load_lock:
            self._load_models_locked()

    def _load_models_locked(self):
        from faster_whisper import WhisperModel
        wake_name, cmd_name, lang = self._model_names()
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        if wake_name == "large-v3-turbo":
            try:
                self._load_gpu(WhisperModel)
                return
            except Exception as e:
                print(f"[listen] graphics card: {e}")
                self.gpu_error = str(e)[:200]
                self.models.clear()
                wake_name, cmd_name, lang = self._model_names()   # now the processor models
        threads = os.cpu_count() or 4
        roles = [("wake", wake_name, 4), ("cmd", cmd_name, max(2, threads - 2))]
        if lang == "auto":
            roles.append(("lid", "base", 4))      # language identification
        else:
            self.models.pop("lid", None)
        for role, name, th in roles:
            if self.models.get(role, (None,))[0] == name:
                continue
            other = next((m for r, m in self.models.items() if r != role and m[0] == name), None)
            if other:
                self.models[role] = other
                continue
            fresh = not any(MODELS_DIR.glob(f"models--Systran--faster-whisper-{name}"))
            if fresh and NO_DOWNLOAD:
                raise RuntimeError(f"the {name} speech model isn't in {MODELS_DIR} and TETHER_NO_DOWNLOAD=1 forbids downloading it")
            self._set("loading", f"Downloading the {name} speech model (once)" if fresh else f"Loading the {name} speech model")
            m = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=th, download_root=str(MODELS_DIR), local_files_only=NO_DOWNLOAD)
            self.models[role] = (name, m)
        self.using = "processor"
        self.vad = VAD()

    def _load_gpu(self, WhisperModel):
        """large-v3-turbo on the NVIDIA card (int8 weights, about 1 GB of video memory) for wake word, commands and language."""
        if not has_nvidia():
            raise RuntimeError("no NVIDIA graphics card found")
        if not gpu_ready():
            if NO_DOWNLOAD:
                raise RuntimeError("graphics card support isn't downloaded and TETHER_NO_DOWNLOAD=1 forbids downloading it")
            self._set("installing", "Downloading graphics card support (about 400 MB, once)", 0.0)
            last = [0.0]

            def prog(p):
                if p - last[0] >= 0.02:
                    last[0] = p
                    self._set("installing", "Downloading graphics card support (about 400 MB, once)", p)
            download_gpu(prog)
        activate_gpu()
        cur = self.models.get("cmd")
        if not cur or cur[0] != "large-v3-turbo":
            fresh = not any(MODELS_DIR.glob("models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"))
            if fresh and NO_DOWNLOAD:
                raise RuntimeError(f"the large-v3-turbo speech model isn't in {MODELS_DIR} and TETHER_NO_DOWNLOAD=1 forbids downloading it")
            self._set("loading", "Downloading the best speech model (about 1.6 GB, once)" if fresh else "Loading the best speech model")
            m = WhisperModel("large-v3-turbo", device="cuda", compute_type="int8_float16", download_root=str(MODELS_DIR), local_files_only=NO_DOWNLOAD)
            m.transcribe(np.zeros(RATE, dtype="float32"), language="en", beam_size=1, without_timestamps=True)  # proves the card works
            cur = ("large-v3-turbo", m)
        self.models = {"wake": cur, "cmd": cur, "lid": cur}
        self.using = "graphics card"
        self.gpu_error = ""
        self.vad = VAD()

    # ---------------------------------------------------------- the loop
    def _run(self):
        try:
            self._prepare()
        except Exception as e:
            print(f"[listen] {e}")
            self._set("error", f"Voice engine: {e}")
            chime("error")
            self.want_command.clear()
            return
        if not self.wake_on() and not self.want_command.is_set() and not self.dictating:
            self._set("off", "Ready")
            return
        import sounddevice as sd

        def on_audio(indata, frames, t, status):
            try:
                self.audio.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass
        failures = 0
        while not self.stop_ev.is_set():
            try:
                stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=CHUNK,
                                        callback=on_audio, device=self._device())
                stream.start()
            except Exception as e:
                print(f"[listen] microphone: {e}")
                self._set("error", f"Can't open the microphone ({e}). Check Windows Settings > Privacy > Microphone, "
                                   "and pick your microphone in Nova's settings.")
                chime("error")
                self.want_command.clear()
                return
            print("[listen] microphone open")
            try:
                self._loop()
                break  # stopped normally
            except Exception as e:  # never die silently: log it and start listening again
                import traceback
                traceback.print_exc()
                failures += 1
                self._set("error", f"Listening hiccup ({e}); restarting…")
                if failures > 5:
                    self._set("error", f"Listening keeps failing: {e}")
                    return
                time.sleep(2)
            finally:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                while not self.audio.empty():
                    self.audio.get_nowait()
                print("[listen] microphone closed")
        if self.state != "error":
            self._set("off")

    def _loop(self):
        pre = collections.deque(maxlen=12)       # ~380 ms before speech starts
        seg, in_speech, silent, voiced = [], False, 0, 0
        mode = None
        wait_until = 0.0
        if self.wake_on() and not self.dictating:
            self._set("wake")
        while not self.stop_ev.is_set():
            if self.dictating != (mode == "dictate"):   # dictation started or ended
                mode = "dictate" if self.dictating else None
                seg, in_speech, silent, voiced = [], False, 0, 0
                pre.clear()
                self.vad.reset()
            if mode == "dictate":
                self.want_command.clear()
            # a command was asked for (hotkey, mic button, follow-up)
            if self.want_command.is_set() and mode != "command":
                self.want_command.clear()
                mode = "command"
                seg, in_speech, silent, voiced = [], False, 0, 0
                self.vad.reset()
                if not self.followup:
                    self._stop_nova_voice()
                    chime("wake")
                wait_until = time.time() + (6 if self.followup else 8)
                self._set("listening", "Listening…")
            if mode is None:
                mode = "wake" if self.wake_on() else None
                if mode is None:
                    if time.time() - self.last_used > 2:
                        return  # nothing to listen for: close the microphone
            try:
                chunk = self.audio.get(timeout=0.25)
            except queue.Empty:
                continue
            if len(chunk) != CHUNK:
                continue
            if mode == "dictate":
                if self._nova_talking():   # don't type what she says herself
                    in_speech, seg, voiced = False, [], 0
                    pre.clear()
                    continue
                if not in_speech and time.time() - self.dict_last > 120:
                    self.stop_dictation("Dictation stopped: nothing said for two minutes.")
                    continue
            p = self.vad(chunk)
            if mode == "command" and not in_speech and time.time() > wait_until:
                mode = None
                self.followup = False
                self.last_used = time.time()
                self._set("wake" if self.wake_on() else "off")
                continue
            if not in_speech:
                pre.append(chunk)
                voiced = voiced + 1 if p > 0.5 else 0
                if voiced >= 3:  # ~100 ms of voice
                    in_speech, seg, silent = True, list(pre), 0
                    if mode == "command":
                        self._set("hearing", "Hearing you…")
                continue
            seg.append(chunk)
            silent = silent + 1 if p < 0.35 else 0
            end_after = {"command": 21, "dictate": 26}.get(mode, 16)   # 0.65 s / 0.8 s / 0.5 s of quiet ends it
            limit = {"command": 30, "dictate": 20}.get(mode, 12) * RATE / CHUNK
            if silent >= end_after or len(seg) >= limit:
                audio = np.concatenate(seg)
                in_speech, seg, voiced = False, [], 0
                pre.clear()
                self.vad.reset()
                if mode == "command":
                    mode = None
                    self.last_used = time.time()
                    self._command(audio)
                    self._set("wake" if self.wake_on() else "off")
                elif mode == "dictate":
                    self._dictate(audio)
                else:
                    self._maybe_wake(audio)

    # ---------------------------------------------------------- understanding
    AR_NAMES = {"nova": ["نوفا", "نوفى", "نوڤا", "نوفه", "نوفة", "نوفاا", "لنوفا"]}

    def _names(self) -> list:
        n = (self.T.cfg["assistant"].get("name") or "Nova").lower()
        extra = {"nova": ["nova", "nover", "novah", "noba", "novia", "noah va", "no va", "know va", "nava"]}.get(n, [])
        return [n] + extra + self.AR_NAMES.get(n, [])

    def _find_wake(self, text: str):
        """Index just after the wake word in `text`, or -1. Works for English and Arabic ("يا نوفا")."""
        low = re.sub(r"[^\w' ]", " ", text.lower())
        words = low.split()
        names = self._names()
        main = names[0]
        ar_main = (self.AR_NAMES.get(main) or [""])[0]
        for i in range(min(len(words), 6)):
            for span in (1, 2):
                w = " ".join(words[i:i + span])
                if not w:
                    continue
                ref = ar_main if (ar_main and ARABIC.search(w)) else main
                if w in names or (span == 1 and len(w) >= 3 and difflib.SequenceMatcher(None, w, ref).ratio() >= 0.75):
                    # cut the original text after the same number of words
                    toks = re.findall(r"\S+", text)
                    return len(" ".join(toks[:i + span])) if i + span <= len(toks) else len(text)
        return -1

    def _transcribe(self, role: str, audio, prompt: str = "", lang: str = "en"):
        """(text, confidence). Confidence is Whisper's average log-probability (0 = sure, below -0.5 = shaky)."""
        name, model = self.models[role]
        if name.endswith(".en"):
            lang = "en"
        big = name == "large-v3-turbo"
        hot = ", ".join(x for x in (self._names()[0].title(), learn.prompt_words(lang, 160)) if x)
        with self.tx_lock:
            segs, _info = model.transcribe(
                clean_audio(audio), language=lang, beam_size=(3 if big else 1) if role == "wake" else (5 if big else 2),
                best_of=1, temperature=0.0, condition_on_previous_text=False, without_timestamps=True, vad_filter=False,
                initial_prompt=prompt or None, hotwords=hot or None, no_speech_threshold=0.6, log_prob_threshold=-1.0)
            segs = [s for s in segs if s.no_speech_prob < 0.8]
        text = re.sub(r"\s+", " ", " ".join(s.text.strip() for s in segs).strip())
        conf = min((s.avg_logprob for s in segs), default=-9.0)
        return text, conf

    def _wake_prompt(self, lang: str) -> str:
        nm = self._names()[0]
        if lang == "ar":
            return f"يا {(self.AR_NAMES.get(nm) or [nm.title()])[0]}،"
        return f"Hey {nm.title()}."

    def _vocab(self, lang: str = "en") -> str:
        if time.time() - self.vocab_t > 600:
            try:
                import apps
                items = apps.all_apps()
                games = [a["name"] for a in items if a["kind"] != "start"]
                start = [a["name"] for a in items if a["kind"] == "start" and len(a["name"]) < 30]
                names, total = [], 0
                for n in games + start:
                    n = re.sub(r"[™®©]", "", n)
                    if total + len(n) > 320:   # a longer prompt makes every transcription slower
                        break
                    names.append(n)
                    total += len(n) + 2
                self.vocab = ", ".join(names)
            except Exception:
                self.vocab = ""
            self.vocab_t = time.time()
        nm = self.T.cfg["assistant"].get("name") or "Nova"
        if lang == "ar":
            ar = (self.AR_NAMES.get(nm.lower()) or [nm])[0]
            return f"يا {ar}، افتحي سبوتيفاي. يا {ar}، الجو عامل ايه النهارده؟ البرامج والألعاب: {self.vocab}."
        return f"{nm}, open Spotify. {nm}, what's the weather? Apps and games on this PC: {self.vocab}."

    HALLUCINATIONS = re.compile(r"^(thank you\.?|thanks for watching!?|you|bye\.?|\.+|subtitles by .*|\[.*\]|\(.*\))$", re.I)

    def _maybe_wake(self, audio):
        if len(audio) < RATE * 0.35:
            return
        lang = self._language(audio)
        # Arabic: the quick model mishears it, so the accurate one listens straight away (and hears the command too)
        role = "cmd" if lang == "ar" or self.models["wake"] is self.models["cmd"] else "wake"
        text, conf = self._transcribe(role, audio, self._wake_prompt(lang) if role == "wake" else self._vocab(lang), lang)
        if not text or self.HALLUCINATIONS.match(text):
            return
        text = learn.apply(text)
        cut = self._find_wake(text)
        self._note(text, cut >= 0)
        if cut < 0:
            return
        rest = text[cut:].strip(" ,.!?،؟")
        print(f"[listen] wake ({lang}, {conf:.2f}): {text!r}")
        self._stop_nova_voice()
        self.lang = lang
        if len(rest) >= 3:
            chime("wake")
            same_model = role == "cmd" or self.models["wake"][0] == self.models["cmd"][0]
            if same_model or conf >= SURE:
                # the quick model was sure: answer now instead of listening to it all again (saves 1.5 to 3 s)
                self._dispatch(rest)
                return
            self._set("hearing", "Got it…")
            full, _ = self._transcribe("cmd", audio, self._vocab(lang), lang)  # same audio, the accurate model
            c2 = self._find_wake(full)
            command = (full[c2:] if c2 >= 0 else full).strip(" ,.!?،؟") or rest
            self._dispatch(command)
        else:
            self.followup = False
            self.want_command.set()

    def _command(self, audio):
        if len(audio) < RATE * 0.3:
            return
        self._set("hearing", "Understanding…")
        lang = self._language(audio)
        self.lang = lang
        text, _ = self._transcribe("cmd", audio, self._vocab(lang), lang)
        if not text or self.HALLUCINATIONS.match(text):
            if not self.followup:
                self._set("listening", "I didn't catch that.")
                chime("error")
            self.followup = False
            return
        self._note(text, True)
        c = self._find_wake(text)
        if 0 <= c and c < 12:  # "Nova, ..." said after the chime anyway
            text = text[c:].strip(" ,.!?،؟")
            if not text:  # just her name: she's listening already
                self.followup = False
                self.want_command.set()
                return
        self._dispatch(text)

    # ---------------------------------------------------------- dictation ("type what I say")
    DICT_STOP = re.compile(
        r"(?:^|[.!?,]\s*)(?:(?:ok |okay |hey )?nova[,.]?\s*)?(?:stop|end|finish|quit|exit|done with)\s+(?:the\s+)?(?:dictation|dictating|typing)[.!]*\s*$"
        r"|(?:^|[.!?،,]\s*)(?:وقف|وقفي|اوقف|أوقف|بطل|بطلي|خلص|خلصي|انهي|أنهي)\s+(?:ال)?(?:كتابه|كتابة|املاء|إملاء)[.!]*\s*$", re.I)
    DICT_UNDO = re.compile(r"^\W*(?:scratch that|delete that|undo that|erase that|امسح(?:ي)?(?:\s+(?:ده|دي|دا|اللي فات|الكلام ده))?)\W*$", re.I)
    DICT_SUBS = [(r"\s*\b(?:new paragraph)\b[.,]?\s*", "\n\n"), (r"\s*\b(?:new line|next line)\b[.,]?\s*", "\n"),
                 (r"\s*(?:سطر جديد|سطر جديدة)[.,،]?\s*", "\n"), (r"\s*\b(?:question mark)\b", "?"), (r"\s*\b(?:full stop)\b", ".")]

    def start_dictation(self) -> bool:
        """Type everything said into the focused window until "stop dictation". False when the engine isn't in."""
        if not (pack_ready() or _importable()):
            return False
        self.dictating, self.dict_last, self.dict_prev = True, time.time(), ""
        self.quiet_until = time.time() + 1.0
        self.last_used = time.time()
        self._ensure_thread()
        self._set("dictating", "Dictating into the window in front. Say “stop dictation” when you're done.")
        return True

    def stop_dictation(self, detail: str = "") -> None:
        if not self.dictating:
            return
        self.dictating = False
        self.last_used = time.time()
        chime("done")
        self._set("wake" if self.wake_on() else "off", detail)

    def _nova_talking(self) -> bool:
        nova = self.T.nova
        if nova.pc_speaking or (nova.pc_queue and not nova.pc_queue.empty()):
            self.quiet_until = time.time() + 0.6
            return True
        return time.time() < self.quiet_until

    def _dictate(self, audio):
        if len(audio) < RATE * 0.3:
            return
        self.dict_last = time.time()
        lang = self._language(audio)
        text, _ = self._transcribe("cmd", audio, "", lang)
        if not text or self.HALLUCINATIONS.match(text):
            return
        text = learn.apply(text).strip()
        self._note(text, False)
        if self.DICT_UNDO.match(text):
            if self.dict_prev:
                import control
                control.press("backspace", min(50, len(self.dict_prev)))
                n = len(self.dict_prev) - 50
                while n > 0:
                    control.press("backspace", min(50, n))
                    n -= 50
                self.dict_prev = ""
            return
        stop = self.DICT_STOP.search(text)
        if stop:
            cut = stop.start() + (1 if text[stop.start():stop.start() + 1] in ".!?" else 0)  # keep the full stop
            text = text[:cut].strip(" ,،")
        for pat, rep in self.DICT_SUBS:
            text = re.sub(pat, rep, text, flags=re.I)
        if text:
            out = text if text.endswith("\n") else text + " "
            import control
            try:
                control.type_text(out)
                self.dict_prev = out
            except Exception as e:
                print(f"[listen] dictation: {e}")
        if stop:
            self.stop_dictation("Dictation stopped.")
        else:
            self._set("dictating", "Dictating. Say “stop dictation” when you're done.")

    def unload_if_idle(self, idle: float = 600) -> bool:
        """Light mode: free the speech models (0.5 to 2 GB) when nothing has used them for 10 minutes and
        "Hey Nova" is off. They load again in a few seconds the next time you talk."""
        if not self.models or self.wake_on() or self.dictating or time.time() - self.last_used < idle:
            return False
        if self.thread and self.thread.is_alive():
            return False
        with self.load_lock, self.tx_lock:
            self.models.clear()
        import gc
        gc.collect()
        print("[listen] speech models freed (not used for a while)")
        return True

    def hear(self, audio) -> dict:
        """Speech recorded on the phone, heard with the PC's models (any thread). {"text", "lang"}."""
        self.last_used = time.time()
        if not self.models:
            if not activate_pack():
                raise RuntimeError("the speech engine isn't installed yet: turn on Hey Nova in Settings once")
            self._load_models()
        lang = self._language(audio)
        text, _ = self._transcribe("cmd", audio, self._vocab(lang), lang)
        if not text or self.HALLUCINATIONS.match(text):
            return {"text": "", "lang": lang}
        text = learn.apply(text)
        c = self._find_wake(text)
        if 0 <= c < 12:
            text = text[c:].strip(" ,.!?،؟")
        self._note(text, True)
        return {"text": text, "lang": lang}

    def _dispatch(self, text: str):
        self.heard = text
        self.followup = False
        print(f"[listen] heard: {text!r}")
        chime("done")
        self._set("thinking", text)
        nova = self.T.nova
        fut = asyncio.run_coroutine_threadsafe(nova.handle(text, device="pc", origin="voice", speak_pc=True, spoken=True), self.T.loop)
        threading.Thread(target=self._after, args=(fut,), daemon=True).start()

    def _after(self, fut):
        """When she asked a question back, listen for the answer without the wake word."""
        try:
            fut.result(timeout=240)
        except Exception as e:
            print(f"[listen] {e}")
            return
        nova = self.T.nova
        last = next((m for m in reversed(nova.history) if m["role"] == "nova"), None)
        if not last or not self.cfg().get("follow_up", True) or not last["text"].rstrip().endswith("?"):
            return
        time.sleep(0.4)
        end = time.time() + 120
        while (nova.pc_speaking or (nova.pc_queue and not nova.pc_queue.empty())) and time.time() < end:
            time.sleep(0.1)
        time.sleep(0.25)
        self.followup = True
        chime("wake")
        self.want_command.set()
        self._ensure_thread()

    def _stop_nova_voice(self):
        try:
            if self.T.nova.pc_speaking:
                self.T.loop.call_soon_threadsafe(self.T.nova.stop_pc_speech)
        except Exception:
            pass
