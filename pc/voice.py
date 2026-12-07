"""Nova's voice: free neural text-to-speech (Microsoft Edge voices via edge-tts),
streamed to the phone and optionally played on the PC speakers.

Falls back to the Windows built-in female voice (SAPI) on the PC, and the phone
falls back to its own on-device voice, if the online voices can't be reached.
"""
import asyncio
import ctypes
import hashlib
import re
import subprocess
import threading
import time
from pathlib import Path

import config

try:
    import edge_tts
except ImportError:  # optional dependency
    edge_tts = None

TTS_DIR = config.DATA_DIR / "tts"
NO_WINDOW = 0x08000000

# Curated female voices (all free). Multilingual ones also speak Arabic and 40+ languages.
VOICES = [
    {"id": "en-US-AvaMultilingualNeural", "label": "Ava · warm, natural (US, multilingual)"},
    {"id": "en-US-EmmaMultilingualNeural", "label": "Emma · bright, friendly (US, multilingual)"},
    {"id": "en-GB-SoniaNeural", "label": "Sonia · crisp British"},
    {"id": "en-GB-LibbyNeural", "label": "Libby · young British"},
    {"id": "en-US-JennyNeural", "label": "Jenny · classic assistant (US)"},
    {"id": "en-US-AriaNeural", "label": "Aria · confident (US)"},
    {"id": "en-AU-NatashaNeural", "label": "Natasha · Australian"},
    {"id": "en-IE-EmilyNeural", "label": "Emily · Irish"},
    {"id": "ar-EG-SalmaNeural", "label": "Salma · Egyptian Arabic"},
    {"id": "ar-SA-ZariyahNeural", "label": "Zariyah · Saudi Arabic"},
]
VOICE_IDS = {v["id"] for v in VOICES}


_PATH = re.compile(r"\b([A-Za-z]):[\\/]((?:[^\\/\n\"<>|*?]+[\\/])*)([^\s\\/\"<>|*?]*)")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def _say_path(m) -> str:
    """E:\\Crack Games\\RDR2\\RDR2.exe -> "RDR2", E:\\ -> "drive E"."""
    last = m[3]
    if not last:
        parts = [p for p in re.split(r"[\\/]", m[2]) if p]
        last = parts[-1] if parts else ""
    if not last:
        return f"drive {m[1].upper()}"
    return re.sub(r"\.(?:exe|lnk|url|bat|cmd|msi)$", "", last, flags=re.I)


def clean_for_speech(text: str) -> str:
    """Make written text sound right when spoken: no markdown, links, paths, emojis or symbols."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "the link", text)
    text = _PATH.sub(_say_path, text)
    text = re.sub(r"\b(on|in|from|to|drive) ([C-Z]):(?![\\/\w])", r"\1 drive \2", text)
    text = re.sub(r"\b([\w-]+)\.(?:exe|lnk)\b", r"\1", text, flags=re.I)
    text = re.sub(r"\b([Dd])rive drive\b", r"\1rive", text)
    text = _EMOJI.sub("", text)
    text = re.sub(r"\n\s*(?:[-*\u2022]|\d+[.)])\s+", ", ", text)    # list items -> "a, b, c"
    text = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", text)
    text = re.sub(r"(?<=\w)_(?=\w)", " ", text)                    # snake_case -> words
    text = text.replace(" & ", " and ").replace("->", " to ").replace("\u2192", " to ")
    text = re.sub(r"[*_`#>|~]+", "", text)
    return re.sub(r"\s+", " ", text).strip()[:1500]


def _key(text, voice, rate, pitch) -> str:
    return hashlib.sha1(f"{voice}|{rate}|{pitch}|{text}".encode("utf-8")).hexdigest()[:20]


def cached_path(text, voice, rate, pitch) -> Path:
    return TTS_DIR / f"{_key(text, voice, rate, pitch)}.mp3"


ARABIC = re.compile("[؀-ۿ]")


def voice_for(text: str, voice: str, language: str = "") -> str:
    """Arabic sentences get an Arabic voice, English ones an English voice, whatever voice is picked."""
    ar = len(ARABIC.findall(text)) >= max(3, len(re.sub(r"\W", "", text)) * 0.3)
    if ar and not voice.startswith("ar-"):
        return "ar-SA-ZariyahNeural" if language == "ar-SA" else "ar-EG-SalmaNeural"
    if not ar and voice.startswith("ar-") and re.search(r"[A-Za-z]{3}", text):
        return "en-US-AvaMultilingualNeural"
    return voice


class _Job:
    """One sentence being turned into speech. Everyone who wants it (the PC speakers, the phone,
    a prefetch) shares this one request and can read the audio while it's still arriving."""

    def __init__(self, text, voice, rate, pitch):
        self.text, self.voice, self.rate, self.pitch = text, voice, rate, pitch
        self.path = cached_path(text, voice, rate, pitch)
        self.chunks: list = []
        self.done = False
        self.error = None
        self.task = None

    async def read(self):
        """The audio as it arrives (async)."""
        i = 0
        while True:
            if i < len(self.chunks):
                yield self.chunks[i]
                i += 1
            elif self.done:
                if self.error and not self.chunks:
                    raise self.error
                return
            else:
                await asyncio.sleep(0.015)


_jobs: dict = {}
_gate = None            # one sentence at a time: several at once make every one of them slow
HEDGE_AFTER = 1.2       # no sound yet after this long: ask again in parallel and use whichever answers first
GIVE_UP_AFTER = 9.0


async def _first_audio(job: _Job):
    """Opens one request; returns (stream, first audio bytes)."""
    it = edge_tts.Communicate(job.text, job.voice, rate=job.rate, pitch=job.pitch).stream()
    try:
        async for c in it:
            if c["type"] == "audio":
                return it, c["data"]
        raise RuntimeError("the voice service sent no audio")
    except BaseException:
        await _close(it)
        raise


async def _close(it):
    try:
        await it.aclose()
    except BaseException:
        pass


async def _fetch(job: _Job):
    """The service usually answers in under a second but sometimes stalls for 3 to 15 seconds.
    A second request sent after a short wait answers fast nearly every time (hedged request)."""
    tries, last, winner = [], None, None
    end = time.time() + GIVE_UP_AFTER
    next_try = 0.0
    try:
        while winner is None:
            now = time.time()
            pending = [t for t in tries if not t.done()]
            if len(tries) < 3 and (now >= next_try or not pending):   # first try, a hedge, or the others failed
                if tries:
                    print(f"[voice] no audio yet, asking again ({len(tries) + 1})")
                tries.append(asyncio.create_task(_first_audio(job)))
                next_try = now + HEDGE_AFTER
                pending = [t for t in tries if not t.done()]
            if not pending:
                raise last or RuntimeError("the voice service isn't answering")
            if now >= end:
                raise RuntimeError("the voice service is too slow right now")
            wait = min(end, next_try) - now if len(tries) < 3 else end - now
            await asyncio.wait(pending, timeout=max(0.01, wait), return_when=asyncio.FIRST_COMPLETED)
            for t in tries:
                if t.done() and not t.cancelled():
                    if t.exception() is None:
                        winner = t.result()
                        break
                    last = t.exception()
    finally:
        for t in tries:
            if not t.done():
                t.cancel()
            elif not t.cancelled() and t.exception() is None and (winner is None or t.result() is not winner):
                await _close(t.result()[0])
    it, first = winner
    job.chunks.append(first)
    try:
        while True:
            c = await asyncio.wait_for(it.__anext__(), 10)
            if c["type"] == "audio":
                job.chunks.append(c["data"])
    except StopAsyncIteration:
        pass
    except Exception as e:       # cut off half way: keep what arrived
        print(f"[voice] stream ended early: {type(e).__name__}")
    finally:
        await _close(it)


async def _run(job: _Job):
    global _gate
    if _gate is None:
        _gate = asyncio.Semaphore(1)
    try:
        if edge_tts is None:
            raise RuntimeError("edge-tts is not installed (pip install edge-tts)")
        async with _gate:
            await _fetch(job)
        TTS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = job.path.with_suffix(".part")
        tmp.write_bytes(b"".join(job.chunks))
        tmp.replace(job.path)
        _prune()
    except asyncio.CancelledError:
        job.error = RuntimeError("stopped")
        raise
    except Exception as e:
        job.error = e
    finally:
        job.done = True
        _jobs.pop(job.path.name, None)


def job(text: str, voice: str, rate: str, pitch: str) -> _Job:
    """The (shared) speech for one sentence; starts it if nobody asked for it yet. Requests queue in order."""
    path = cached_path(text, voice, rate, pitch)
    j = _jobs.get(path.name)
    if j:
        return j
    j = _Job(text, voice, rate, pitch)
    if path.exists():
        j.chunks, j.done = [path.read_bytes()], True
        return j
    _jobs[path.name] = j
    j.task = asyncio.create_task(_run(j))
    return j


async def stream(text: str, voice: str, rate: str, pitch: str):
    """Yields mp3 chunks as they are generated (and caches the full file)."""
    async for c in job(text, voice, rate, pitch).read():
        yield c


async def synth(text: str, voice: str, rate: str, pitch: str) -> Path:
    j = job(text, voice, rate, pitch)
    async for _ in j.read():
        pass
    if j.error and not j.path.exists():
        raise j.error
    return j.path


def _prune(keep: int = 300):
    files = sorted(TTS_DIR.glob("*.mp3"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[keep:]:
        p.unlink(missing_ok=True)


# ------------------------------------------------------------ PC speakers
_play_lock = threading.RLock()
_mci = ctypes.windll.winmm.mciSendStringW


def _play_mp3_blocking(path: Path):
    with _play_lock:
        alias = "nova"
        _mci(f"close {alias}", None, 0, None)
        if _mci(f'open "{path}" type mpegvideo alias {alias}', None, 0, None) == 0:
            _mci(f"play {alias} wait", None, 0, None)
            _mci(f"close {alias}", None, 0, None)


_stop = threading.Event()


class _Growing:
    """A file that's still being downloaded: read() waits for more bytes until the job is done."""

    def __init__(self, j):
        self.j, self.i, self.buf = j, 0, b""

    def read(self, n=-1):
        while True:
            while self.i < len(self.j.chunks):
                self.buf += self.j.chunks[self.i]
                self.i += 1
            done = self.j.done or _stop.is_set()
            if self.buf and (n is not None and n >= 0 or done):   # a partial read is fine for the decoder
                if n is None or n < 0:
                    out, self.buf = self.buf, b""
                else:
                    out, self.buf = self.buf[:n], self.buf[n:]
                return out
            if done:
                return b""
            time.sleep(0.01)


def _play_streaming(j) -> bool:
    """Plays the speech while it's still arriving (needs the voice pack's PyAV + sounddevice).
    False if that isn't available, so the caller can fall back."""
    try:
        import av
        import numpy as np
        import sounddevice as sd
    except Exception:
        return False
    while not j.chunks and not j.done and not _stop.is_set():
        time.sleep(0.01)
    if _stop.is_set() or not j.chunks:
        return True     # stopped before it started, or nothing to play (the caller reports the error)
    box = av.open(_Growing(j), format="mp3", mode="r")
    out = None
    try:
        rs = av.AudioResampler(format="s16", layout="mono", rate=24000)
        out = sd.OutputStream(samplerate=24000, channels=1, dtype="int16", latency="low")
        out.start()
        for frame in box.decode(audio=0):
            if _stop.is_set():
                out.abort()
                break
            for r in rs.resample(frame):
                out.write(np.ascontiguousarray(r.to_ndarray().reshape(-1, 1)))
        else:
            time.sleep(0.12)   # let the last samples out
    finally:
        box.close()
        if out:
            out.close()
    return True


def play_job_blocking(j) -> None:
    """Speaks one sentence on the PC speakers, starting as soon as the first audio arrives."""
    with _play_lock:
        _stop.clear()
        try:
            if _play_streaming(j):
                if j.error and not j.chunks:
                    raise j.error
                return
        except Exception as e:
            if not j.chunks:
                raise
            print(f"[voice] streaming playback: {e}; playing the file instead")
    while not j.done and not _stop.is_set():
        time.sleep(0.02)
    if _stop.is_set():
        return
    if j.error and not j.path.exists():
        raise j.error
    _play_mp3_blocking(j.path)


def stop_pc_audio():
    _stop.set()
    _mci("stop nova", None, 0, None)


def _sapi_blocking(text: str):
    t = text.replace("'", "''")
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female) } catch {}; "
          f"$s.Speak('{t}')")
    with _play_lock:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       creationflags=NO_WINDOW, capture_output=True, timeout=120)


async def speak_on_pc(text: str, voice: str, rate: str, pitch: str):
    text = clean_for_speech(text)
    if not text:
        return
    try:
        await asyncio.to_thread(play_job_blocking, job(text, voice_for(text, voice), rate, pitch))
    except Exception as e:
        print(f"[voice] neural voice failed ({e}); using Windows voice")
        await asyncio.to_thread(_sapi_blocking, text)
