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


async def stream(text: str, voice: str, rate: str, pitch: str):
    """Yields mp3 chunks as they are generated and caches the full file."""
    if edge_tts is None:
        raise RuntimeError("edge-tts is not installed (pip install edge-tts)")
    TTS_DIR.mkdir(parents=True, exist_ok=True)
    path = cached_path(text, voice, rate, pitch)
    parts = []
    comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            parts.append(chunk["data"])
            yield chunk["data"]
    if parts:
        tmp = path.with_suffix(".part")
        tmp.write_bytes(b"".join(parts))
        tmp.replace(path)
        _prune()


async def synth(text: str, voice: str, rate: str, pitch: str) -> Path:
    path = cached_path(text, voice, rate, pitch)
    if not path.exists():
        async for _ in stream(text, voice, rate, pitch):
            pass
    return path


def _prune(keep: int = 300):
    files = sorted(TTS_DIR.glob("*.mp3"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[keep:]:
        p.unlink(missing_ok=True)


# ------------------------------------------------------------ PC speakers
_play_lock = threading.Lock()
_mci = ctypes.windll.winmm.mciSendStringW


def _play_mp3_blocking(path: Path):
    with _play_lock:
        alias = "nova"
        _mci(f"close {alias}", None, 0, None)
        if _mci(f'open "{path}" type mpegvideo alias {alias}', None, 0, None) == 0:
            _mci(f"play {alias} wait", None, 0, None)
            _mci(f"close {alias}", None, 0, None)


def stop_pc_audio():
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
        path = await synth(text, voice, rate, pitch)
        await asyncio.to_thread(_play_mp3_blocking, path)
    except Exception as e:
        print(f"[voice] neural voice failed ({e}); using Windows voice")
        await asyncio.to_thread(_sapi_blocking, text)
