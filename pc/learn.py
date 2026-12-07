"""What Nova learns about how you talk and what you do, kept on this PC (data/learned.json).

- words:  names and words you use (people, games, places). They prime speech recognition, so they're heard right.
- fixes:  things speech recognition got wrong and what you meant ("our dr2" -> "RDR2", "نوفة" -> "نوفا").
          They come from "no, I said ...", from fixing a message in the app, and from Nova herself when she
          works out what a misheard word meant. Every later transcript is corrected with them.
- habits: what you ask for and when, so the quick buttons offer what you usually do at this time of day.
"""
import difflib
import json
import re
import threading
import time
from datetime import datetime

import config

PATH = config.DATA_DIR / "learned.json"
_lock = threading.Lock()
_cache = None
MAX_WORDS, MAX_FIXES, MAX_HABITS = 300, 400, 3000
ARABIC = re.compile("[؀-ۿ]")


def _load() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(PATH.read_text("utf-8"))
        except Exception:
            _cache = {}
        _cache.setdefault("words", [])
        _cache.setdefault("fixes", {})
        _cache.setdefault("habits", [])
    return _cache


def _save() -> None:
    d = _load()
    d["words"] = d["words"][-MAX_WORDS:]
    if len(d["fixes"]) > MAX_FIXES:
        d["fixes"] = dict(list(d["fixes"].items())[-MAX_FIXES:])
    d["habits"] = d["habits"][-MAX_HABITS:]
    tmp = PATH.with_suffix(".tmp")
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(PATH)


def _key(s: str) -> str:
    s = re.sub(r"[^\w' ]+", " ", s.lower())
    s = re.sub(r"[أإآ]", "ا", s)
    return re.sub(r"\s+", " ", s).strip()


# ------------------------------------------------------------ words
def words() -> list:
    return list(_load()["words"])


def add_word(word: str) -> bool:
    w = re.sub(r"\s+", " ", (word or "").strip(" .,!?،؟\"'"))[:60]
    if len(w) < 2:
        return False
    with _lock:
        d = _load()
        d["words"] = [x for x in d["words"] if x.lower() != w.lower()] + [w]
        _save()
    return True


def remove_word(word: str) -> None:
    with _lock:
        d = _load()
        d["words"] = [x for x in d["words"] if x.lower() != (word or "").lower()]
        _save()


def prompt_words(lang: str = "en", limit: int = 220) -> str:
    """Learned words for the speech model's prompt, newest first, in the language being spoken."""
    out, total = [], 0
    for w in reversed(_load()["words"]):
        if (lang == "ar") != bool(ARABIC.search(w)) and ARABIC.search(w):
            continue
        if total + len(w) > limit:
            break
        out.append(w)
        total += len(w) + 2
    return ", ".join(out)


# ------------------------------------------------------------ fixes
def fixes() -> dict:
    return dict(_load()["fixes"])


def add_fix(heard: str, meant: str) -> bool:
    h, m = _key(heard), (meant or "").strip(" .,!?،؟")
    if not h or not m or h == _key(m) or len(h) > 60 or len(m) > 60:
        return False
    with _lock:
        d = _load()
        d["fixes"].pop(h, None)
        d["fixes"][h] = m
        _save()
    if len(m.split()) <= 4:
        add_word(m)
    return True


def remove_fix(heard: str) -> None:
    with _lock:
        _load()["fixes"].pop(_key(heard), None)
        _save()


def apply(text: str) -> str:
    """The transcript with every learned fix applied (whole words only, any case)."""
    fx = _load()["fixes"]
    if not fx or not text:
        return text
    for heard in sorted(fx, key=len, reverse=True):
        pat = r"(?<![\w])" + r"\s+".join(re.escape(p) for p in heard.split()) + r"(?![\w])"
        text = re.sub(pat, lambda _m, r=fx[heard]: r, text, flags=re.I)
    return text


def learn_correction(before: str, after: str) -> list:
    """You said "no, I said X" or fixed a message: learn which words were misheard. Returns the pairs learned."""
    a, b = re.findall(r"\S+", before or ""), re.findall(r"\S+", after or "")
    if not a or not b:
        return []
    ka, kb = [_key(x) for x in a], [_key(x) for x in b]
    learned = []
    sm = difflib.SequenceMatcher(None, ka, kb, autojunk=False)
    if sm.ratio() < 0.3 and (len(a) > 4 or len(b) > 4):
        return []  # a different sentence, not a fix of the same one
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "replace" and i2 - i1 <= 4 and j2 - j1 <= 4:
            heard, meant = " ".join(a[i1:i2]), " ".join(b[j1:j2])
            if add_fix(heard, meant):
                learned.append((heard, meant))
    return learned


CORRECTION = re.compile(
    r"^(?:no[,.!]?\s+)?(?:i said|i meant|i mean|i didn'?t say [^,]+,?\s*i said)\s+(.+)$"
    r"|^(?:لا[،,]?\s*)?(?:انا\s+|أنا\s+)?(?:قلت|قصدي|بقول|كنت بقول|اقصد|أقصد)\s+(.+)$", re.I)


def correction_of(text: str):
    """The corrected request in "no, I said open RDR2" / "لا، قلت افتح سبوتيفاي", or None."""
    m = CORRECTION.match((text or "").strip())
    return (m[1] or m[2]).strip(" .") if m else None


# ------------------------------------------------------------ habits
def record(command: str, label: str = "") -> None:
    c = re.sub(r"\s+", " ", (command or "").strip().lower())[:80]
    if not c or len(c) < 3:
        return
    with _lock:
        _load()["habits"].append({"t": int(time.time()), "c": c, "l": (label or command).strip()[:40]})
        if len(_load()["habits"]) % 10 == 0:
            _save()


def flush() -> None:
    with _lock:
        _save()


def suggestions(n: int = 4, now: float = None) -> list:
    """What you usually ask for around this time: [{"command", "label", "count"}], best first."""
    now = now or time.time()
    t = datetime.fromtimestamp(now)
    mins_now = t.hour * 60 + t.minute
    weekend_now = t.weekday() >= 5
    score, label, count = {}, {}, {}
    for h in _load()["habits"]:
        ht = datetime.fromtimestamp(h["t"])
        gap = abs(ht.hour * 60 + ht.minute - mins_now)
        gap = min(gap, 1440 - gap)
        if gap > 120:
            continue
        age_days = (now - h["t"]) / 86400
        w = (1 - gap / 150) * (0.5 ** (age_days / 21)) * (1.3 if (ht.weekday() >= 5) == weekend_now else 0.8)
        score[h["c"]] = score.get(h["c"], 0) + w
        label[h["c"]] = h["l"]
        count[h["c"]] = count.get(h["c"], 0) + 1
    best = sorted((c for c in score if count[c] >= 2), key=lambda c: -score[c])[:n]
    return [{"command": c, "label": label[c], "count": count[c]} for c in best]


def summary() -> dict:
    d = _load()
    return {"words": list(d["words"]), "fixes": [{"heard": k, "meant": v} for k, v in d["fixes"].items()],
            "habits": len(d["habits"]), "suggestions": suggestions()}


def forget_habits() -> None:
    with _lock:
        _load()["habits"] = []
        _save()
