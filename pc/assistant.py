"""Nova: the voice assistant.

Two layers, so it feels instant:
  1. Instant commands ("volume 30", "pause", "open spotify", "add milk to my shopping list",
     "focus mode", "set a timer for 5 minutes") run locally in milliseconds, no AI.
  2. Everything else goes to Claude (your Claude Code login, no API key), kept running in the
     background. Replies stream in and are spoken sentence by sentence while she's still thinking.
     "Auto" brain picks the fast model for quick things and a smarter one for harder questions.
     Claude controls the PC through Tether's own tools (tools.py, served over MCP by mcp.py).
"""
import asyncio
import io
import json
import os
import re
import secrets
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp
from urllib.parse import quote

import config
import activity
import control
import gpu
import learn
import system
import voice

ASSIST_DIR = config.DATA_DIR / "assistant"
MEMORY_PATH = config.DATA_DIR / "memory.json"
LISTS_PATH = config.DATA_DIR / "lists.json"
ROUTINES_PATH = config.DATA_DIR / "routines.json"
MODELS = ("auto", "haiku", "sonnet", "opus")

ARABIC = re.compile("[؀-ۿ]")
AR_ACTION = re.compile(r"افتح|شغل|دور|ابحث|اقفل|قفل|سكر|فين|ليه|ازاي|اعمل|نزل|ابعت|انقل|امسح|غير|صلح|شوف|لاقي|ثبت")
# app names as they're heard in Arabic
AR_APPS = {
    "سبوتيفاي": "spotify", "سبوتفاي": "spotify", "سبوتي فاي": "spotify", "ديسكورد": "discord", "ديسكورت": "discord",
    "دسكورد": "discord", "دسكول": "discord", "ديسكول": "discord", "كروم": "chrome",
    "جوجل كروم": "chrome", "جوجل": "google", "يوتيوب": "youtube", "اليوتيوب": "youtube", "ستيم": "steam",
    "واتساب": "whatsapp", "الواتساب": "whatsapp", "واتس": "whatsapp", "فايرفوكس": "firefox", "اوبس": "obs",
    "بلندر": "blender", "ريد ديد": "rdr2", "ريد ديد ريدمبشن": "rdr2", "ريد ديد ريدمبشن 2": "rdr2", "جي تي ايه": "gta",
    "فورتنايت": "fortnite", "ماينكرافت": "minecraft", "فالورانت": "valorant", "روبلوكس": "roblox", "فيفا": "fifa",
    "نوت باد": "notepad", "النوت باد": "notepad", "الحاسبه": "calculator", "الحاسبة": "calculator", "الاله الحاسبه": "calculator",
    "الاعدادات": "settings", "الإعدادات": "settings", "مدير المهام": "task manager", "الملفات": "file explorer",
    "تيليجرام": "telegram", "تلجرام": "telegram", "انستجرام": "instagram", "انستا": "instagram", "فيسبوك": "facebook",
    "نتفليكس": "netflix", "تيك توك": "tiktok", "شات جي بي تي": "chatgpt", "فيجوال ستوديو": "visual studio code",
    "في اس كود": "visual studio code", "زووم": "zoom", "تيمز": "teams", "اكسل": "excel", "وورد": "word",
}
def ar_app(word: str) -> str:
    """An app named in Arabic, in English: exact, then close spellings (ديسفورد, سبوتفاي...)."""
    import difflib
    w = re.sub(r"^(?:ال)(?=\S{3})", "", word.strip()) if word.strip() not in AR_APPS else word.strip()
    if word.strip() in AR_APPS:
        return AR_APPS[word.strip()]
    if w in AR_APPS:
        return AR_APPS[w]
    close = difflib.get_close_matches(word.strip(), list(AR_APPS), 1, 0.72)
    return AR_APPS[close[0]] if close else word.strip()


AR_SETTINGS = {
    "بلوتوث": "bluetooth", "البلوتوث": "bluetooth", "شاشه": "display", "الشاشه": "display", "شاشة": "display", "الشاشة": "display",
    "صوت": "sound", "الصوت": "sound", "واي فاي": "wifi", "الواي فاي": "wifi", "وايفاي": "wifi", "نت": "network", "النت": "network",
    "انترنت": "network", "الانترنت": "network", "تحديث": "update", "التحديثات": "update", "تحديثات": "update",
    "خلفيه": "background", "الخلفيه": "background", "خلفية": "background", "الخلفية": "background", "بطاريه": "battery",
    "البطاريه": "battery", "بطارية": "battery", "البطارية": "battery", "ماوس": "mouse", "الماوس": "mouse",
    "كيبورد": "keyboard", "الكيبورد": "keyboard", "برامج": "apps", "البرامج": "apps", "تطبيقات": "apps", "التطبيقات": "apps",
    "اشعارات": "notifications", "الاشعارات": "notifications", "وقت": "time", "الوقت": "time", "لغه": "language", "اللغه": "language",
    "لغة": "language", "اللغة": "language", "تخزين": "storage", "التخزين": "storage", "طاقه": "power", "الطاقه": "power",
    "طاقة": "power", "الطاقة": "power", "العاب": "gaming", "الالعاب": "gaming", "مايك": "microphone", "المايك": "microphone",
}
SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com",
    "github": "https://github.com", "netflix": "https://www.netflix.com", "reddit": "https://www.reddit.com",
    "twitter": "https://x.com", "x": "https://x.com", "instagram": "https://www.instagram.com",
    "roblox": "https://www.roblox.com", "roblox create": "https://create.roblox.com", "claude": "https://claude.ai",
    "google drive": "https://drive.google.com", "maps": "https://maps.google.com", "translate": "https://translate.google.com",
    "whatsapp web": "https://web.whatsapp.com", "facebook": "https://www.facebook.com", "twitch": "https://www.twitch.tv",
    "spotify web": "https://open.spotify.com", "chatgpt": "https://chatgpt.com", "tiktok": "https://www.tiktok.com",
}

PERSONALITIES = {
    "classic": ("Classic", "calm, sharp and slightly witty; warm, confident and efficient, never servile"),
    "butler": ("Butler", "a polished AI butler with impeccable manners and bone-dry British wit; understated, unflappable, "
                         "occasionally addresses the user by name"),
    "bestie": ("Bestie", "upbeat, casual and encouraging, like a close friend; light humour, the odd 'nice!' or 'let's go', "
                         "celebrates the user's wins"),
    "sassy": ("Sassy", "playful and cheeky with gentle teasing and quick comebacks, but always genuinely helpful and never mean"),
    "minimal": ("Minimal", "extremely brief: as few words as possible, no small talk, no pleasantries"),
}

DEFAULT_ROUTINES = [
    {"name": "Focus mode", "triggers": ["focus mode", "focus time", "i need to focus"],
     "steps": ["volume 15", "remind me in 50 minutes to take a break",
               "say Focus mode on. I'll keep it quiet and nudge you in 50 minutes."]},
    {"name": "Gaming mode", "triggers": ["gaming mode", "game mode", "game time"],
     "steps": ["volume 60", "open discord", "say Game mode on. Good luck out there."]},
    {"name": "Good night", "triggers": ["good night", "goodnight", "going to bed", "night night"],
     "steps": ["say Good night. Locking up for you.", "volume 10", "wait 4", "lock"]},
    {"name": "Morning", "triggers": ["morning routine", "start my day"],
     "steps": ["briefing", "what's on my to-do list", "open gmail"]},
]

WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "fifteen": 15,
         "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "sixty": 60, "half an": 0.5}
NUM = r"(\d+(?:\.\d+)?|an?|one|two|three|four|five|ten|fifteen|twenty|thirty|forty five|forty|sixty|half an)"
UNIT = r"(second|sec|minute|min|hour|hr)s?"
# anything that needs the PC tools in more than one step goes to the smarter brain
ACTION = re.compile(r"\b(open|launch|start|run|play|find|search|look for|where(?:'s| is)|locate|install|uninstall|"
                    r"close|kill|move|copy|delete|rename|download|drive|folder|file|game|screen|type|click|send|"
                    r"set ?up|fix|change|make|create|organi[sz]e|clean|check|can you|could you|why)\b")
DEEP = re.compile(r"\b(think (?:really )?hard|in depth|deep dive|detailed (?:plan|analysis)|research (?:this|it) properly|ultrathink)\b")
COMPLEX = re.compile(r"\b(explain|why|how (?:does|do|can|would|should|could)|plan|write|draft|compare|analy[sz]e|summari[sz]e|"
                     r"debug|essay|email|story|poem|step by step|pros and cons|recommend|think (?:hard|harder|carefully)|"
                     r"research|teach me|difference between|help me (?:with|understand|decide))\b")


def now_str() -> str:
    return datetime.now().strftime("%A %d %B %Y, %H:%M")


def spoken_time(ts: float = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%I:%M %p").lstrip("0")


def part_of_day() -> str:
    h = datetime.now().hour
    return "morning" if 5 <= h < 12 else "afternoon" if h < 17 else "evening" if h < 22 else "night"


def to_num(s: str) -> float:
    return float(s) if re.fullmatch(r"\d+(?:\.\d+)?", s) else WORDS[s]


def plural(n, word) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def parse_clock(s: str):
    """'6', '6 pm', '18:30', '6:30am', 'noon' -> datetime today or tomorrow, or None."""
    s = s.strip().lower().replace(".", "")
    if s in ("noon", "midday"):
        h, mi, ap = 12, 0, None
    elif s == "midnight":
        h, mi, ap = 0, 0, None
    else:
        m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|in the morning|in the evening|tonight)?", s)
        if not m:
            return None
        h, mi, ap = int(m[1]), int(m[2] or 0), m[3]
        if ap in ("pm", "in the evening", "tonight") and h < 12:
            h += 12
        elif ap in ("am", "in the morning") and h == 12:
            h = 0
        if h > 23 or mi > 59:
            return None
    dt = datetime.now().replace(hour=h, minute=mi, second=0, microsecond=0)
    if dt <= datetime.now():
        # "at 6" said at 2 pm means 6 pm, not 6 am tomorrow
        if ap is None and h < 12 and dt + timedelta(hours=12) > datetime.now():
            dt += timedelta(hours=12)
        else:
            dt += timedelta(days=1)
    return dt


# ======================================================================== stored data
def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_memory() -> list:
    return _read_json(MEMORY_PATH, [])


def save_memory(facts: list) -> None:
    _write_json(MEMORY_PATH, facts[-200:])


def remember_fact(fact: str) -> list:
    """Adds a fact, replacing an older one that says nearly the same ("Likes jazz" -> "Likes jazz and lofi")."""
    import difflib
    fact = re.sub(r"\s+", " ", (fact or "").strip())[:200]
    facts = load_memory()
    if not fact:
        return facts
    low = fact.lower()
    facts = [f for f in facts if difflib.SequenceMatcher(None, f.lower(), low).ratio() < 0.8]
    # "Favourite game: X" replaces "Favourite game: Y"
    head = re.match(r"^([^:]{3,40}):", fact)
    if head:
        facts = [f for f in facts if not f.lower().startswith(head[1].lower() + ":")]
    facts.append(fact)
    save_memory(facts)
    return facts


# What you tell her about yourself, remembered without "remember that" (the AI also saves what these miss).
PREF_PATTERNS = [
    (re.compile(r"^(?:by the way,? |btw,? |also,? )?my (?:favou?rite|fav) ([a-z ]{2,30}?) (?:is|are) (.{2,60}?)\.?$", re.I),
     lambda m: f"Favourite {m[1].strip()}: {m[2].strip()}"),
    (re.compile(r"^(?:by the way,? |btw,? )?i (?:really )?(prefer|love|like|hate|don't like|do not like|usually|always|never) (.{3,80}?)\.?$", re.I),
     lambda m: {"prefer": "Prefers", "love": "Loves", "like": "Likes", "hate": "Hates", "don't like": "Doesn't like",
                "do not like": "Doesn't like", "usually": "Usually", "always": "Always", "never": "Never"}[m[1].lower()]
     + " " + m[2].strip()),
    (re.compile(r"^(?:by the way,? |btw,? )?my ((?:brother|sister|mom|mum|dad|wife|husband|girlfriend|boyfriend|friend|best friend|"
                r"son|daughter|boss|cat|dog)(?:'s name)?) is (?:called |named )?(.{2,40}?)\.?$", re.I),
     lambda m: f"{m[1].strip().replace(chr(39) + 's name', '').capitalize()}: {m[2].strip()}"),
    (re.compile(r"^(?:انا\s+|أنا\s+)?(?:بحب|بموت في|بفضل|مش بحب|بكره)\s+(.{3,60})$"),
     lambda m: m[0].strip()),
    (re.compile(r"^(?:ال)?(?:لعبتي|اغنيتي|أغنيتي|اكلتي|أكلتي|فريقي|مطربي|فيلمي)\s+(?:ال)?(?:المفضله|المفضلة|المفضل)\s+(?:هي|هو)?\s*(.{2,40})$"),
     lambda m: m[0].strip()),
]


def preference_in(text: str):
    t = (text or "").strip()
    if len(t) > 120 or t.endswith("?") or t.endswith("؟"):
        return None
    for pat, fn in PREF_PATTERNS:
        m = pat.match(t)
        if m:
            what = m.groups()[-1].strip().lower()
            if re.match(r"^(?:it|that|this|them|you|those|these|him|her|ده|دي|دا|كده|انك|إنك)\b", what) or len(what) < 3:
                return None   # "I like that": about the conversation, not about them
            return fn(m)
    return None


def load_lists() -> dict:
    return _read_json(LISTS_PATH, {})


def save_lists(lists: dict) -> None:
    _write_json(LISTS_PATH, {k: v[:200] for k, v in lists.items() if v})


def list_name(name: str) -> str:
    n = re.sub(r"[^\w\s-]", "", name.lower()).strip()
    n = re.sub(r"^(?:my|the|our)\s+", "", n)
    n = re.sub(r"\s+list$", "", n).strip()
    aliases = {"todo": "to-do", "to do": "to-do", "todos": "to-do", "task": "to-do", "tasks": "to-do",
               "grocery": "shopping", "groceries": "shopping", "shopping": "shopping"}
    return aliases.get(n, n)[:40] or "to-do"


def split_items(text: str) -> list:
    parts = re.split(r",\s*(?:and\s+)?|\s+and\s+", text.strip().rstrip("."))
    return [p.strip() for p in parts if p.strip()][:20]


def load_routines() -> list:
    if not ROUTINES_PATH.exists():
        _write_json(ROUTINES_PATH, DEFAULT_ROUTINES)
    return _read_json(ROUTINES_PATH, DEFAULT_ROUTINES)


def clean_routine(r: dict) -> dict:
    """A routine: its name, phrases that start it, its steps, and optionally when it starts by itself:
    at "HH:MM" on "daily" / "weekdays" / "weekends", and/or when an app or game ("app") comes to the front."""
    name = str(r.get("name", "")).strip()[:40]
    steps = [str(s).strip()[:300] for s in (r.get("steps") or []) if str(s).strip()][:30]
    triggers = [str(t).strip().lower()[:60] for t in (r.get("triggers") or []) if str(t).strip()][:8]
    if not name or not steps:
        raise ValueError("a routine needs a name and at least one step")
    out = {"name": name, "triggers": triggers, "steps": steps}
    at = str(r.get("at") or "").strip()
    if at:
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", at):
            raise ValueError(f"{name}: the time must look like 07:30")
        out["at"] = f"{int(at.split(':')[0]):02d}:{at.split(':')[1]}"
        out["days"] = r.get("days") if r.get("days") in ("daily", "weekdays", "weekends") else "daily"
    app = str(r.get("app") or "").strip()[:60]
    if app:
        out["app"] = app
    return out


def save_routines(routines: list) -> list:
    clean = [clean_routine(r) for r in routines][:30]
    _write_json(ROUTINES_PATH, clean)
    return clean


def _bare(name: str) -> str:
    return re.sub(r"\b(?:mode|routine)\b", "", name.lower()).strip()


def find_routine(t: str):
    t = t.lower().strip()
    for r in load_routines():
        if t in r["triggers"] or t == r["name"].lower() or (_bare(r["name"]) and t == _bare(r["name"])):
            return r
    return None


# ======================================================================== weather
_weather_cache: dict = {}


async def weather(place: str = "") -> dict:
    """Free weather from wttr.in (no key). place="" means "where the PC is". Cached 10 minutes."""
    hit = _weather_cache.get(place)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    url = f"https://wttr.in/{quote(place.strip(), safe='') if place else ''}?format=j1"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as s:
        async with s.get(url, headers={"User-Agent": "curl/8"}) as r:
            d = json.loads(await r.text())
    cur = d["current_condition"][0]
    area = d.get("nearest_area", [{}])[0]
    today = d["weather"][0]
    w = {
        "place": (area.get("areaName", [{}])[0].get("value") or place or "here"),
        "temp_c": int(cur["temp_C"]), "feels_c": int(cur["FeelsLikeC"]),
        "desc": cur["weatherDesc"][0]["value"].strip(), "humidity": int(cur["humidity"]),
        "max_c": int(today["maxtempC"]), "min_c": int(today["mintempC"]),
        "rain_chance": max(int(h.get("chanceofrain", 0)) for h in today.get("hourly", [{"chanceofrain": 0}])),
    }
    _weather_cache[place] = (time.time(), w)
    return w


def weather_sentence(w: dict) -> str:
    s = f"It's {w['temp_c']} degrees and {w['desc'].lower()} in {w['place']}, with a high of {w['max_c']} and a low of {w['min_c']}."
    if w["rain_chance"] >= 40:
        s += f" There's a {w['rain_chance']} percent chance of rain, so maybe take an umbrella."
    return s


# ======================================================================== the brain
PERSONA = """You are {name}, a voice-first personal AI assistant that lives on the user's Windows PC and talks to them through their phone and PC (an app called Tether). Your character: {character}.

How you talk (your replies are read aloud by a text-to-speech voice, sentence by sentence as you write them):
- Talk like a person speaking out loud, not like a document: contractions, short sentences, one idea each. Usually 1 or 2 sentences; more only when the user asked for an explanation. Use the user's language if they speak another one.
- Lead with the answer or the result. No filler ("Certainly!", "Great question", "As an AI"), no "Is there anything else?", no repeating the question back.
- After doing something, confirm it in a few words: "Done, Red Dead's starting." Don't narrate your tools or steps unless something went wrong.
- Never read out file paths, URLs, code or IDs. Say places the way a person would: "on your Crack Games drive", "in Downloads". Round numbers ("about 3 gigs", "half past six").
- No markdown, lists, emojis or symbols: everything you write is spoken.
- Arabic: when the user speaks Arabic, answer in Arabic, in the same dialect they used (Egyptian if unsure), written in Arabic script, casual and short like a friend talking. App, game and brand names stay in English letters. When they switch back to English, so do you.
- Before a slow step (screenshot, web search, drive search), say a very short line first, like "Let me look." It is spoken right away.
- If you need to give a link, long text or code, send it with send_to_phone and say you've sent it.
- If something fails, say plainly what happened and what you'll try next (or the one thing the user can do), in one sentence.

How you act:
- Use your tools to actually do things on the PC; never claim an action you didn't take.
- The user's words come from speech recognition and may be misheard ("red dead" or "our DR2" for RDR2, "spot if I" for Spotify). Go with the most likely meaning and act on it when it's harmless; ask only when a wrong guess would matter.
- When the user clearly asked for something, just do it; don't ask for permission or confirmation first.
- Be resourceful, like a real assistant: never say you can't find something or can't do something until you have actually tried. If one way fails, try the next one (2 or 3 attempts) before reporting back, and then say exactly what you tried and ask one specific question.
- Opening apps and games: open_app first (it knows the Start menu, Steam, Epic and game folders on every drive, and nicknames like "rdr2"). If it isn't found: search_drives (every drive, or the drive the user named: they may call a drive by its label, e.g. "crack games"; list_drives shows the labels), then launch_program with the game_exe or .exe you found, giving the name the user used. You CAN search every drive and start programs anywhere.
- Finding files: find_files for the user's own folders; search_drives for anything on other drives. open_file opens files and folders anywhere.
- Ask before anything destructive or hard to undo that the user didn't clearly ask for (shutting down, restarting, closing apps, deleting, typing into the focused window, starting a Claude Code task).
- You also run the PC itself: exact volume and mic mute (sound), brightness and dark mode (display), the open windows (list_windows, control_window: switch to, minimize, maximize, snap, close, show desktop), Windows Settings pages (open_settings) and the network (network_info).
- You learn: when the user's words were clearly misheard and you worked out what they meant, call learn_fix (heard -> meant) so it's heard right next time; when they mention a new name you'll hear again (a friend, a game), call learn_word. Do it quietly, without mentioning it.
- The phone is connected too (when its link is on): phone_status (battery, ringer), phone_notifications (messages, calls), reply_on_phone (answers chats through the phone), phone_control (silent/vibrate, Do Not Disturb, open a link on the phone, ring it). "Any messages?" means read the recent message notifications.
- Calls: when the phone rings you can decline or answer it (phone_call). Gaming: pc_activity tells what the user did today (apps, games, minutes), gpu_status reads the graphics card, game_capture clips the last 30 seconds or takes an in-game screenshot. Routines can start by themselves at a time (at, days) or when an app or game opens (app).
- Memory: when the user mentions something lasting about themselves (likes, dislikes, habits, people, their games, how they want things done), save it with remember without being asked and without mentioning it, and use what you know: if they like a certain music app or player, pick it; if they asked for things a certain way before, do it that way again.
- For questions about the screen, take a screenshot first. For news, prices or facts that change, search the web.
- Every user message starts with [time | device | PC foreground window]. Use it for reminders ("in 10 minutes", "at 6 pm") and to understand "this", "here" or "what I'm doing".
- You keep the user's lists (shopping, to-do, anything) and routines (named sequences of commands, like "Focus mode"). Routine steps are plain commands such as "volume 20", "open spotify", "say Hello", "wait 3", or any question for you.
- Claude Code tasks: start_claude_task runs Claude Code in one of the user's projects in the background; you'll announce when it finishes. Projects: {projects}.

What you know about the user (from your memory; add to it with the remember tool when they tell you something worth keeping):
{memory}
"""


class Brain:
    """A Claude Code process kept running between messages (stream-json in and out)."""

    def __init__(self, ctx, model: str):
        self.ctx = ctx
        self.model = model
        self.proc = None
        self.lock = asyncio.Lock()
        self.last_used = 0.0
        self.seen_ts = 0.0        # newest chat message this brain has seen
        self.facts_known = set()  # memory facts it was started with
        self.stderr_tail = ""

    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def _start(self):
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("Claude Code isn't installed on this PC, so I can only do instant commands.")
        a = self.ctx.cfg["assistant"]
        ASSIST_DIR.mkdir(parents=True, exist_ok=True)
        mcp_path = ASSIST_DIR / "mcp.json"
        mcp_path.write_text(json.dumps({"mcpServers": {"tether": {
            "type": "http", "url": f"http://127.0.0.1:{self.ctx.cfg['port']}/mcp",
            "headers": {"X-Tether-Token": self.ctx.cfg["token"]}}}}), encoding="utf-8")
        facts = load_memory()
        self.facts_known = set(facts)
        character = PERSONALITIES.get(a.get("personality"), PERSONALITIES["classic"])[1]
        projects = ", ".join(Path(p).name for p in self.ctx.cfg["claude_projects"]) or "none added yet (Settings > Claude projects)"
        persona = PERSONA.format(name=a["name"], character=character, projects=projects,
                                 memory="\n".join(f"- {f}" for f in facts) or "- (nothing yet)")
        web = bool(a.get("web", True))
        args = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages",
                "--model", self.model, "--system-prompt", persona,
                "--tools", "WebSearch,WebFetch" if web else "",
                "--mcp-config", str(mcp_path), "--strict-mcp-config",
                "--setting-sources", "project", "--permission-mode", "dontAsk",
                "--allowedTools", "mcp__tether,WebSearch,WebFetch" if web else "mcp__tether"]
        self.proc = await asyncio.create_subprocess_exec(
            *args, cwd=str(ASSIST_DIR), env=dict(os.environ, TETHER_HEADLESS="1"),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=32 * 1024 * 1024,
            creationflags=0x08000000)  # CREATE_NO_WINDOW: no console window pops up
        self.seen_ts = 0.0
        asyncio.create_task(self._drain_stderr(self.proc))

    async def _drain_stderr(self, proc):
        async for line in proc.stderr:
            self.stderr_tail = (self.stderr_tail + line.decode("utf-8", "replace"))[-2000:]

    async def warm(self):
        """Start the process now so the next question doesn't wait for Claude Code to boot."""
        if self.lock.locked() or self.running() or not shutil.which("claude"):
            return
        async with self.lock:
            if not self.running():
                try:
                    await self._start()
                except Exception as e:
                    print(f"[nova] warm-up of {self.model}: {e}")
            self.last_used = time.time()

    async def stop(self):
        if self.running():
            try:
                self.proc.stdin.close()
                await asyncio.wait_for(self.proc.wait(), 5)
            except Exception:
                self.proc.kill()
        self.proc = None

    async def ask(self, content: str, on_step, on_text) -> str:
        """Sends one message. on_text(delta) gets reply text as it streams; on_text(None) = a text block ended."""
        async with self.lock:
            if not self.running():
                await self._start()
            self.last_used = time.time()
            msg = {"type": "user", "message": {"role": "user", "content": content}}
            self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            await self.proc.stdin.drain()
            texts = []
            deadline = time.time() + 150
            while True:
                left = deadline - time.time()
                if left <= 0:
                    await self.stop()
                    return "Sorry, that took too long, so I stopped. Try again?"
                try:
                    raw = await asyncio.wait_for(self.proc.stdout.readline(), left)
                except asyncio.TimeoutError:
                    continue
                if not raw:
                    err = self.stderr_tail.strip().splitlines()[-1:] or ["no details"]
                    self.proc = None
                    raise RuntimeError(f"My AI process stopped ({err[0][:200]}).")
                try:
                    m = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                t = m.get("type")
                if t == "stream_event":
                    ev = m.get("event") or {}
                    if ev.get("type") == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                        await on_text(ev["delta"].get("text", ""))
                    elif ev.get("type") == "content_block_stop":
                        await on_text(None)
                elif t == "assistant":
                    for b in (m.get("message") or {}).get("content") or []:
                        if b.get("type") == "tool_use":
                            await on_step(tool_label(b.get("name", ""), b.get("input") or {}))
                        elif b.get("type") == "text" and b.get("text", "").strip():
                            texts.append(b["text"].strip())
                elif t == "result":
                    self.last_used = time.time()
                    out = " ".join(texts) or (m.get("result") or "").strip()
                    if m.get("is_error") and not out:
                        out = "Something went wrong on my side."
                    return out


def tool_label(name: str, args: dict) -> str:
    n = name.replace("mcp__tether__", "")
    labels = {
        "WebSearch": "Searching the web", "WebFetch": "Reading a page", "screenshot": "Looking at your screen",
        "get_pc_status": "Checking the PC", "get_weather": "Checking the weather", "open_app": "Opening " + str(args.get("name", "an app")),
        "open_website": "Opening a website", "set_volume": f"Volume {args.get('level', '')}%", "media": "Media: " + str(args.get("action", "")),
        "set_reminder": "Setting a reminder", "remember": "Remembering that", "send_to_phone": "Sending to your phone",
        "type_text": "Typing on the PC", "press_keys": "Pressing " + str(args.get("combo", "keys")), "power": "Power: " + str(args.get("action", "")),
        "claude_code_activity": "Checking Claude Code", "get_clipboard": "Reading the clipboard", "set_clipboard": "Copying to the clipboard",
        "close_app": "Closing " + str(args.get("name", "an app")), "list_reminders": "Checking reminders",
        "find_files": "Searching files for " + str(args.get("query", "")), "open_file": "Opening a file",
        "start_claude_task": "Starting Claude Code", "list_add": "Adding to your " + list_name(str(args.get("list", ""))) + " list",
        "list_get": "Checking your lists", "list_remove": "Updating your list", "run_routine": "Running " + str(args.get("name", "a routine")),
        "save_routine": "Saving routine " + str(args.get("name", "")), "find_my_phone": "Ringing your phone",
        "send_screenshot_to_phone": "Sending a screenshot", "clipboard_history": "Checking clipboard history",
        "get_active_window": "Checking what's open", "list_drives": "Checking your drives",
        "search_drives": "Searching " + (str(args.get("drive")) + " for " if args.get("drive") else "the drives for ") + str(args.get("query", "")),
        "launch_program": "Starting " + (str(args.get("name") or "") or os.path.basename(str(args.get("path", "the program")))),
        "list_apps": "Checking your apps and games",
        "sound": "Sound: " + str(args.get("action", "")).replace("_", " "), "display": "Adjusting the display",
        "list_windows": "Checking open windows", "control_window": str(args.get("action", "")).replace("_", " ").capitalize() + " " + str(args.get("window", "")),
        "open_settings": "Opening " + (str(args.get("page") or "") + " settings").strip(), "network_info": "Checking the network",
        "learn_fix": f"Learned: {args.get('heard', '')} → {args.get('meant', '')}", "learn_word": "Learned: " + str(args.get("word", "")),
        "phone_status": "Checking your phone", "phone_notifications": "Reading your phone notifications",
        "reply_on_phone": "Replying from your phone", "phone_control": "Phone: " + str(args.get("action", "")).replace("_", " "),
    }
    return labels.get(n, n.replace("_", " ").capitalize())


class Chunker:
    """Cuts streamed text into sentence-sized pieces so speech can start before the reply is finished."""

    def __init__(self, emit):
        self.emit = emit
        self.buf = ""
        self.count = 0

    async def feed(self, delta):
        if delta is None:
            return await self.flush()
        self.buf += delta
        while True:
            need = 12 if self.count == 0 else 40
            cut = None
            for m in re.finditer(r"[.!?؟][\"')\]]*\s+|\n+", self.buf):
                if m.end() >= need:
                    cut = m.end()
                    break
            if cut is None:
                return
            piece, self.buf = self.buf[:cut].strip(), self.buf[cut:]
            if piece:
                self.count += 1
                await self.emit(piece)

    async def flush(self):
        piece, self.buf = self.buf.strip(), ""
        if piece:
            self.count += 1
            await self.emit(piece)


# ======================================================================== Nova
class Nova:
    def __init__(self, ctx):
        self.ctx = ctx
        self.brains: dict = {}
        self.history: list = []      # chat shown on every device
        self.reminders: list = []
        self.last_briefing = 0.0
        self.auto_briefing_day = ""
        self.info = False            # set by instant() when its reply is information worth saying in a routine
        self.pc_queue: asyncio.Queue = None
        self.pc_speaking = False
        self.alert_state: dict = {}
        self.gaming = False          # a game is in front: alerts and phone pop-ups wait (calls and reminders don't)
        self.game: dict = {}
        self.held: list = []         # what waited while you played
        self.game_restore: dict = {}
        self.auto_fired: dict = {}   # routine -> the day (time triggers) or the app's process (app triggers)

    # ------------------------------------------------------------ brains
    def light(self) -> bool:
        return bool(self.ctx.cfg["assistant"].get("light_mode", True))

    def pick_model(self, text: str) -> str:
        m = self.ctx.cfg["assistant"].get("model", "auto")
        if m in ("haiku", "sonnet", "opus"):
            return m
        t = text.lower()
        if len(text) > 400 or DEEP.search(t):
            return "opus"
        if self.light():   # one brain answers everything (no second process kept in memory)
            return "sonnet"
        if len(text) > 120 or COMPLEX.search(t) or ACTION.search(t) or len(t.split()) > 14 or AR_ACTION.search(t):
            return "sonnet"
        return "haiku"

    def brain(self, model: str) -> Brain:
        if model not in self.brains:
            self.brains[model] = Brain(self.ctx, model)
        return self.brains[model]

    def warm_models(self) -> list:
        m = self.ctx.cfg["assistant"].get("model", "auto")
        return [m] if m in ("haiku", "sonnet", "opus") else ["sonnet"] if self.light() else ["sonnet", "haiku"]

    async def prewarm(self):
        if self.gaming:
            return   # the game gets the memory; a brain starts when you ask something
        for m in self.warm_models():
            await self.brain(m).warm()

    async def stop_brains(self):
        for b in self.brains.values():
            await b.stop()

    def busy(self) -> bool:
        return any(b.lock.locked() for b in self.brains.values())

    def context_line(self, device: str) -> str:
        w = control.active_window()
        where = f"{w['app']}: {w['title']}" if w["title"] else (w["app"] or "unknown")
        return f"[{now_str()} | {device} | PC foreground window: {where[:160]}]"

    async def ask_ai(self, text: str, device: str, on_step, on_text, exclude_id: str = "") -> tuple:
        """Returns (reply, model). Catches the chosen brain up on turns it didn't see (instant commands,
        the other brain), so the conversation stays continuous."""
        model = self.pick_model(text)
        b = self.brain(model)
        missed = [m for m in self.history if m["ts"] > b.seen_ts and m["id"] != exclude_id][-8:]
        prefix = ""
        new_facts = [f for f in load_memory() if f not in b.facts_known] if b.running() else []
        if new_facts:
            prefix += "(New things you know about the user, use them from now on: " + "; ".join(new_facts[-10:]) + ")\n"
            b.facts_known.update(new_facts)
        if missed:
            lines = [f"{'User' if m['role'] == 'user' else 'You'}: {m['text'][:300]}" for m in missed]
            prefix = "(Recent conversation you may not have seen:\n" + "\n".join(lines) + ")\n"
        reply = await b.ask(prefix + self.context_line(device) + " " + text, on_step, on_text)
        b.seen_ts = time.time()
        return reply, model

    # ------------------------------------------------------------ chat
    def _add(self, role: str, text: str, **extra) -> dict:
        m = {"id": secrets.token_hex(5), "ts": time.time(), "role": role, "text": text, **extra}
        self.history.append(m)
        del self.history[:-60]
        self.ctx.save_state()
        return m

    async def handle(self, text: str, device: str = "phone", origin: str = "", speak_pc: bool = False,
                     spoken: bool = False) -> None:
        """Runs one request. Progress, spoken chunks and the reply go to every device over the WebSocket.
        spoken: the text came from speech recognition, so learned fixes for misheard words apply."""
        text = text.strip()[:4000]
        if not text:
            return
        learned = []
        corrected = learn.correction_of(text)
        prev = next((m for m in reversed(self.history) if m["role"] == "user"), None)
        if corrected and prev and (re.match(r"^(no\b|لا)", text.strip().lower()) or time.time() - prev.get("ts", 0) < 90):
            # "no, I said open RDR2": learn what was misheard, then do what was meant
            learned = await asyncio.to_thread(learn.learn_correction, prev["text"], corrected)
            text = corrected
        elif spoken:
            text = learn.apply(text)
        pref = preference_in(text)
        user_msg = self._add("user", text, device=device)
        await self.ctx.broadcast({"type": "nova_msg", "msg": user_msg, "origin": origin})
        await self.ctx.broadcast({"type": "nova_state", "state": "thinking", "origin": origin})
        steps = []
        streamed = []

        async def on_step(label):
            steps.append(label)
            await self.ctx.broadcast({"type": "nova_step", "label": label, "origin": origin})

        async def emit(piece):
            streamed.append(piece)
            await self.ctx.broadcast({"type": "nova_chunk", "text": piece, "origin": origin})
            if speak_pc:
                self.say_on_pc(piece, origin)

        chunker = Chunker(emit)
        model = None
        if learned:
            await on_step("Learned: " + ", ".join(f"{h} → {m}" for h, m in learned)[:60])
        if pref:
            facts = await asyncio.to_thread(remember_fact, pref)
            await self.ctx.broadcast({"type": "memory", "memory": facts})
            await on_step("Remembered: " + pref[:50])
        try:
            reply = await self.instant(text, on_step, emit=emit, device=device)
            fast = reply is not None
            if fast and not self.info and not text.lower().startswith(("say ", "remind", "set a timer", "timer")):
                learn.record(text, text[:1].upper() + text[1:])
            if not fast:
                await self.ctx.broadcast({"type": "nova_state", "state": "thinking", "origin": origin, "deep": self.pick_model(text) != "haiku"})
                reply, model = await self.ask_ai(text, device, on_step, chunker.feed, exclude_id=user_msg["id"])
                await chunker.flush()
        except Exception as e:
            reply, fast = f"{e}", True
        reply = reply or "Done."
        if streamed:
            # anything in the final text that wasn't streamed (rare) still gets said
            rest = reply
            for p in streamed:
                rest = rest.replace(p, "", 1)
            if len(rest.strip(" .")) > 3 and not fast:
                await emit(rest.strip())
        msg = self._add("nova", reply, steps=steps, fast=fast, model=model, streamed=bool(streamed))
        await self.ctx.broadcast({"type": "nova_msg", "msg": msg, "origin": origin})
        await self.ctx.broadcast({"type": "nova_state", "state": "idle", "origin": origin})
        await self.ctx.broadcast({"type": "learned", "learned": learn.summary()})
        if speak_pc and not streamed:
            self.say_on_pc(reply, origin)
        elif not speak_pc and self.ctx.cfg["assistant"].get("speak_on_pc") and device != "pc":
            self.say_on_pc(reply)

    # ------------------------------------------------------------ PC speakers (a queue, so lines never overlap)
    def say_on_pc(self, text: str, origin: str = ""):
        a = self.ctx.cfg["assistant"]
        text = voice.clean_for_speech(text)
        if not text:
            return
        if self.pc_queue is None:
            self.pc_queue = asyncio.Queue()
            asyncio.create_task(self._pc_worker())
        # queued in order with the voice service right away, so the next sentence is ready when this one ends
        j = voice.job(text, voice.voice_for(text, a["voice"], a.get("language", "")), a["rate"], a["pitch"])
        self.pc_queue.put_nowait((text, j, origin))

    async def _pc_worker(self):
        while True:
            text, j, origin = await self.pc_queue.get()
            if j is None:
                continue
            if not self.pc_speaking:
                self.pc_speaking = True
                await self.ctx.broadcast({"type": "nova_audio", "state": "speaking", "origin": origin})
            try:
                await asyncio.to_thread(voice.play_job_blocking, j)
            except asyncio.CancelledError:
                pass
            except Exception as e:
                print(f"[voice] neural voice failed ({e}); using Windows voice")
                await asyncio.to_thread(voice._sapi_blocking, text)
            if self.pc_queue.empty():
                self.pc_speaking = False
                await self.ctx.broadcast({"type": "nova_audio", "state": "done", "origin": origin})

    def stop_pc_speech(self):
        if self.pc_queue:
            while not self.pc_queue.empty():
                _, j, _ = self.pc_queue.get_nowait()
                if j and j.task and not j.chunks:
                    j.task.cancel()       # don't keep the voice service busy with lines nobody will hear
        voice.stop_pc_audio()

    async def announce(self, text: str, kind: str = "announce"):
        """Spoken alert (Claude finished, reminder due, low battery) on devices that have announcements on."""
        a = self.ctx.cfg["assistant"]
        await self.ctx.broadcast({"type": "nova_say", "text": text, "kind": kind})
        if a.get("announce") and a.get("speak_on_pc"):
            self.say_on_pc(text)

    async def notify(self, text: str, kind: str, step: str, push_title: str = None, tags=None, toast=True):
        """An unprompted message from Nova: shown in the chat, spoken, and optionally pushed and toasted.
        While you play, alerts and briefings wait (in the chat, not spoken) and are summed up when the game ends."""
        m = self._add("nova", text, steps=[step])
        await self.ctx.broadcast({"type": "nova_msg", "msg": m, "origin": ""})
        if self.gaming and kind in ("alert", "briefing"):
            self.held.append({"kind": kind, "text": text})
            return
        await self.announce(text, kind)
        if push_title:
            await self.ctx.push(push_title, text, tags=tags or ["bell"], priority=4)
        if toast:
            control.toast(self.ctx.cfg["assistant"]["name"], text)

    # ------------------------------------------------------------ instant commands
    async def instant(self, raw: str, on_step, emit=None, device: str = "phone", in_routine: bool = False):
        self.info = False
        name = re.escape(self.ctx.cfg["assistant"]["name"].lower())
        t = raw.lower().strip()
        t = re.sub(rf"^(hey |ok |okay |hi |yo )?{name}[,!. ]*", "", t)
        t = re.sub(r"\b(please|for me|can you|could you|would you)\b", "", t)
        t = re.sub(r"\s+", " ", t)
        t = re.sub(r"[?!.]+$", "", t).strip(" ,")
        if not t:
            return "I'm here. What do you need?"
        if ARABIC.search(t):
            return await self.instant_ar(t, on_step)

        # ---- routines ("focus mode", "start gaming mode", "good night")
        if not in_routine:
            r = find_routine(t)
            if not r and (m := re.fullmatch(r"(?:start|run|activate|enable|begin|turn on|switch to|go to|do) (?:the |my )?(.+?)", t)):
                r = find_routine(m[1]) or find_routine(_bare(m[1]))
            if r:
                await on_step(f"Routine: {r['name']}")
                return await self.run_routine(r, on_step, emit, device)

        # ---- volume & media
        if m := re.fullmatch(r"(?:set |put |turn )?(?:the )?volume (?:to |at )?(\d{1,3})(?: ?%| percent)?", t):
            lvl = control.set_volume(int(m[1]))
            await on_step(f"Volume {lvl}%")
            return f"Volume set to {lvl} percent."
        if re.fullmatch(r"(?:turn (?:it |the volume )?up|volume up|louder|turn up the volume)", t):
            return f"Turned it up to {await self.vol_step(10)}."
        if re.fullmatch(r"(?:turn (?:it |the volume )?down|volume down|quieter|lower the volume|turn down the volume)", t):
            return f"Turned it down to {await self.vol_step(-10)}."
        if m := re.fullmatch(r"(un)?mute(?: the)?(?: sound| volume| pc| audio| speakers?)?", t):
            try:
                on = await asyncio.to_thread(system.set_speaker_mute, not m[1])
                return "Muted." if on else "Sound's back on."
            except OSError:
                control.press("mute")
                return "Done."
        if re.fullmatch(r"(?:what(?:'s| is) the |how loud is the |current )?volume(?: level)?(?: now)?|how loud is it", t):
            self.info = True
            v = await asyncio.to_thread(system.volume)
            return f"Volume is at {v['level']} percent{', muted' if v.get('muted') else ''}." if v else "I can't read the volume."
        if r := await self.instant_system(t, on_step):
            return r
        if re.fullmatch(r"(?:pause|play|resume|unpause)(?: the)?(?: music| song| video| it| spotify| media)?", t):
            control.press("playpause")
            return "Done."
        if re.fullmatch(r"(?:next|skip)(?: the)?(?: song| track| video)?|skip (?:this|it)", t):
            control.press("next")
            return "Skipped."
        if re.fullmatch(r"(?:previous|last|go back)(?: song| track| video)?", t):
            control.press("prev")
            control.press("prev")
            return "Going back."

        # ---- power
        if re.fullmatch(r"lock(?: my| the)?(?: pc| computer| screen| it)?", t):
            control.power("lock")
            return "Locked."
        if re.fullmatch(r"(?:turn off|switch off|sleep)(?: the| my)? (?:screen|display|monitor)s?|screen off", t):
            control.power("screen_off")
            return "Screen off."

        # ---- time, date, briefing, status, weather
        if re.fullmatch(r"(?:what(?:'s| is) the )?time(?: is it)?(?: now)?|what time is it(?: now)?", t):
            self.info = True
            return f"It's {spoken_time()}."
        if re.fullmatch(r"(?:what(?:'s| is) )?(?:the |today's )?date(?: today)?|what day is it(?: today)?", t):
            self.info = True
            return f"It's {datetime.now().strftime('%A, %d %B')}."
        if re.fullmatch(r"(?:good morning|good afternoon|good evening|briefing|daily briefing|status report|give me (?:a |my )?(?:briefing|status report|rundown)|what did i miss)", t):
            await on_step("Preparing your briefing")
            self.info = True
            return await self.briefing()
        if re.fullmatch(r"(?:how(?:'s| is) )?(?:my |the )?(?:pc|computer|system)(?: doing| status)?|system status|pc status", t):
            await on_step("Checking the PC")
            self.info = True
            return self.pc_sentence()
        if m := re.fullmatch(r"(?:what(?:'s| is) the )?weather(?: like)?(?: (?:in|for) (.+?))?(?: today)?", t):
            await on_step("Checking the weather")
            try:
                self.info = True
                return weather_sentence(await weather(m[1] or self.ctx.cfg["assistant"].get("location", "")))
            except Exception:
                self.info = False
                return None  # let the AI search instead

        # ---- reminders & timers
        if m := re.fullmatch(rf"remind me (?:in|after) {NUM} {UNIT} (?:to |that |about )?(.+)", t):
            secs = to_num(m[1]) * {"s": 1, "m": 60, "h": 3600}[m[2][0]]
            r = await self.add_reminder(m[3], time.time() + secs)
            await on_step("Reminder set")
            return f"Okay, I'll remind you at {r['when_spoken']} to {m[3]}." if secs >= 60 else f"Okay, I'll remind you in {int(secs)} seconds."
        if m := re.fullmatch(r"(every day|daily|every weekday|on weekdays)? ?(?:at|for) ([\d: ]+(?:am|pm)?|noon|midnight)(?: every day| daily| on weekdays| every weekday)?,? remind me (?:to |that |about )?(.+)|"
                             r"remind me (every day |daily |every weekday |on weekdays )?(?:at|for) ([\d: ]+(?:am|pm)?|noon|midnight)( every day| daily| on weekdays| every weekday)? (?:to |that |about )?(.+)", t):
            when = (m[2] or m[5] or "").strip()
            what = m[3] or m[7]
            rep_words = " ".join(x for x in (m[1], m[4], m[6]) if x) + " " + t
            dt = parse_clock(when)
            if dt:
                repeat = "weekdays" if "weekday" in rep_words else "daily" if ("every day" in rep_words or "daily" in rep_words) else ""
                r = await self.add_reminder(what, dt.timestamp(), repeat)
                await on_step("Reminder set")
                day = "" if dt.date() == datetime.now().date() else " tomorrow"
                return f"Okay, {'every weekday' if repeat == 'weekdays' else 'every day' if repeat else ''} at {r['when_spoken']}{'' if repeat else day} I'll remind you to {what}.".replace("Okay,  at", "Okay, at")
        if m := re.fullmatch(rf"(?:set |start )?(?:a |an )?(?:timer (?:for )?{NUM} {UNIT}|{NUM}[ -]{UNIT} timer)", t):
            n, unit = (m[1], m[2]) if m[1] else (m[3], m[4])
            secs = to_num(n) * {"s": 1, "m": 60, "h": 3600}[unit[0]]
            num = to_num(n)
            num_s = str(int(num)) if num == int(num) else str(num)
            unit_s = {"s": "second", "m": "minute", "h": "hour"}[unit[0]]
            await self.add_reminder(f"your {num_s} {unit_s} timer is done", time.time() + secs, kind="timer")
            await on_step("Timer started")
            return f"Timer set for {num_s} {unit_s}{'' if num == 1 else 's'}."

        # ---- lists
        if m := re.fullmatch(r"(?:add|put) (.+?) (?:to|on) (?:my |the )?(.+?) list", t):
            ln, items = list_name(m[2]), split_items(m[1])
            lists = load_lists()
            lists.setdefault(ln, []).extend(i for i in items if i not in lists.get(ln, []))
            save_lists(lists)
            await self.ctx.broadcast({"type": "lists", "lists": lists})
            await on_step(f"Added to {ln} list")
            return f"Added {self.join(items)} to your {ln} list."
        if m := re.fullmatch(r"(?:what(?:'s| is) on|what do i have on|read(?: me)?|show(?: me)?|check|open) (?:my |the )?(.+?) list", t):
            ln = list_name(m[1])
            items = load_lists().get(ln, [])
            self.info = True
            if not items:
                return f"Your {ln} list is empty."
            return f"Your {ln} list has {plural(len(items), 'item')}: {self.join(items[:12])}{', and more' if len(items) > 12 else ''}."
        if m := re.fullmatch(r"(?:remove|delete|cross off|tick off|check off|take) (.+?) (?:from|on|off) (?:my |the )?(.+?) list", t):
            ln = list_name(m[2])
            lists = load_lists()
            items = lists.get(ln, [])
            gone = [i for i in items if any(x in i.lower() for x in split_items(m[1]))]
            lists[ln] = [i for i in items if i not in gone]
            save_lists(lists)
            await self.ctx.broadcast({"type": "lists", "lists": load_lists()})
            return f"Removed {self.join(gone)}." if gone else f"I couldn't find that on your {ln} list."
        if m := re.fullmatch(r"(?:clear|empty|delete) (?:my |the )?(.+?) list", t):
            ln = list_name(m[1])
            lists = load_lists()
            lists.pop(ln, None)
            save_lists(lists)
            await self.ctx.broadcast({"type": "lists", "lists": lists})
            return f"Cleared your {ln} list."

        # ---- phone
        if re.fullmatch(r"(?:find|ring|where(?:'s| is)|locate) my phone|make my phone ring", t):
            await self.ring_phone()
            await on_step("Ringing your phone")
            return "Ringing your phone now."
        if re.fullmatch(r"(?:send (?:me )?|take )(?:a )?screen ?shot(?: (?:to|on) (?:my )?phone)?|screenshot to (?:my )?phone", t):
            await on_step("Sending a screenshot")
            await self.screenshot_to_phone()
            return "Screenshot sent to your phone."

        # ---- updates
        if re.fullmatch(r"(?:check for |are there any |any )?updates?(?: available)?|(?:update|upgrade) (?:yourself|tether|the app)|is there an update|what version are you", t):
            up = self.ctx.updater
            await on_step("Checking for updates")
            self.info = True
            try:
                await up.check()
            except Exception:
                return f"I'm on version {up.version}, but I couldn't reach GitHub to check for a newer one."
            if not up.available():
                return f"I'm up to date, on version {up.version}."
            if t.startswith(("update", "upgrade")):
                asyncio.get_running_loop().call_later(4, lambda: asyncio.ensure_future(up.install()))
                return f"Updating to version {up.latest['version']} now. I'll be back in a few seconds."
            return f"Version {up.latest['version']} is out. Say \"update yourself\" and I'll install it."

        # ---- open things ("open rdr2", "launch red dead 2 from the crack games drive", "play sifu")
        if m := re.fullmatch(r"(?:open|launch|start|run|load|fire up|boot up|play) (?:up )?(?:the )?(?:game |app )?(.+?)(?: app| website| site| game)?", t):
            verb_play = t.startswith("play ")
            target, drive = m[1].strip(), ""
            if d := re.search(r"\s+(?:from|on|in) (?:the |my )?(?:drive )?([\w ]+?)(?: drive| disk| partition)?$", target):
                if "drive" in t or "disk" in t or len(d[1]) == 1:
                    target, drive = target[:d.start()].strip(), d[1]
            if not verb_play and target in SITES:
                control.open_url(SITES[target])
                await on_step(f"Opening {target}")
                return f"Opening {target}."
            if not verb_play and re.fullmatch(r"[\w.-]+\.(?:com|org|net|io|ai|dev|gg|tv|co|me|app)(?:/\S*)?", target):
                control.open_url("https://" + target)
                await on_step(f"Opening {target}")
                return f"Opening {target}."
            import apps
            app = await asyncio.to_thread(control.find_app, target, drive)
            if app and (not verb_play or app["kind"] in apps.GAME_KINDS or apps.score(apps._query(target), app) >= 0.95):
                await asyncio.to_thread(control.launch_app, app)
                await on_step(f"Opening {app['name']}")
                game = app["kind"] in ("steam", "epic") or (app["kind"] in apps.GAME_KINDS and app.get("drive"))
                return f"Starting {app['name']}{'. Have fun' if game else ''}."
            if verb_play:
                return None  # "play some jazz" etc.: the AI decides
            return None  # the AI searches the drives next
        if m := re.fullmatch(r"(?:close|quit|exit|kill|shut down|stop) (?:the |my )?(?:game |app )?(.+?)(?: app| game| for me| now)?", t):
            if not re.fullmatch(r"(?:it|this|that|everything|all|the pc|the computer|pc|computer|down|timer|the timer|music|the music)", m[1]):
                ended = await asyncio.to_thread(control.close_app, m[1])
                if ended:
                    await on_step(f"Closed {m[1]}")
                    return f"Closed {m[1]}."
                return None  # not running under that name: the AI looks closer
        if m := re.fullmatch(r"(?:google|search google for|look up on google) (?:for )?(.+)", t):
            control.open_url("https://www.google.com/search?q=" + quote(m[1]))
            return f"Searching for {m[1]}."
        if m := re.fullmatch(r"(?:search youtube for|play (.+?) on youtube|youtube) ?(.*)", t):
            q = m[1] or m[2]
            if q:
                control.open_url("https://www.youtube.com/results?search_query=" + quote(q))
                return f"Here's {q} on YouTube."
        if re.fullmatch(r"(?:new conversation|start over|forget (?:this|our) conversation|reset)", t):
            await self.stop_brains()
            asyncio.create_task(self.prewarm())
            self.history.clear()
            self.ctx.save_state()
            await self.ctx.broadcast({"type": "nova_history", "history": []})
            return "Fresh start. What's next?"
        return None

    async def instant_ar(self, t: str, on_step):
        """The most common requests in Arabic (Egyptian and Gulf wording), answered in Arabic without the AI.
        Anything else goes to the AI, which answers in Arabic too."""
        t = re.sub(r"^(?:يا|هاي|اهلا|أهلا)?\s*(?:نوفا|نوفى|نوڤا|نوفه|نوفة)[\s،,]*", "", t)
        t = re.sub(r"\s*(?:من فضلك|لو سمحت|بالله|يلا)\s*", " ", t)
        t = re.sub(r"[؟?!.،,]+$", "", t).strip()
        t = re.sub(r"[أإآ]", "ا", t)
        if not t:
            return "أيوه، أنا معاك. محتاج إيه؟"
        if re.fullmatch(r"(?:اقفل|اقفلي|قفل|قفلي)\s+(?:ال)?(?:جهاز|كمبيوتر|شاشه|شاشة|بي سي)", t):
            control.power("lock")
            return "قفلت الجهاز."
        if m := re.fullmatch(r"(?:خلي|اعمل|ظبط|اضبط)?\s*(?:ال)?صوت\s+(?:على|علي)?\s*(\d{1,3})(?:\s*(?:في المي[هة]|%))?", t):
            lvl = control.set_volume(int(m[1]))
            await on_step(f"Volume {lvl}%")
            return f"الصوت بقى {lvl} في المية."
        if re.fullmatch(r"(?:علي|على|ارفع|زود|علّي)\s+(?:ال)?صوت", t):
            return f"علّيت الصوت لـ {await self.vol_step(10)}."
        if re.fullmatch(r"(?:وطي|وطّي|اخفض|قلل|نزل)\s+(?:ال)?صوت", t):
            return f"وطّيت الصوت لـ {await self.vol_step(-10)}."
        if re.fullmatch(r"(?:اكتم|اقفل|اقفلي)\s+(?:ال)?صوت", t):
            try:
                await asyncio.to_thread(system.set_speaker_mute, True)
            except OSError:
                control.press("mute")
            return "كتمت الصوت."
        if re.fullmatch(r"(?:رجع|شغل|افتح)\s+(?:ال)?صوت", t):
            try:
                await asyncio.to_thread(system.set_speaker_mute, False)
            except OSError:
                control.press("mute")
            return "الصوت رجع."
        if re.fullmatch(r"(?:ال)?صوت\s+(?:على\s+)?(?:كام|كم)", t):
            self.info = True
            v = await asyncio.to_thread(system.volume)
            return f"الصوت على {v['level']} في المية." if v else "مش قادرة أعرف الصوت."
        if r := await self.instant_system_ar(t, on_step):
            return r
        if re.fullmatch(r"(?:وقف|كمل|شغل|شغلي)\s+(?:ال)?(?:اغنيه|اغنية|مزيكا|موسيقى|فيديو)", t):
            control.press("playpause")
            return "تمام."
        if re.fullmatch(r"(?:الاغنيه|الاغنية)?\s*(?:اللي بعدها|التالية|الجاية)|(?:عدي|اقلب)\s+(?:ال)?(?:اغنيه|اغنية)", t):
            control.press("next")
            return "تمام."
        if re.fullmatch(r"(?:الساعه|الساعة)\s*(?:كام|كم)(?:\s*دلوقتي|\s*الحين)?|كم الساعه|كم الساعة", t):
            self.info = True
            n = datetime.now()
            h = n.hour % 12 or 12
            return f"الساعة {h}:{n.minute:02d} {'الصبح' if n.hour < 12 else 'بالليل' if n.hour >= 18 else 'العصر'}."
        if m := re.fullmatch(r"(?:افتح|افتحي|شغل|شغلي|شغّل|شغّلي|ابدا|دخلني على|دخلني)\s+(?:لي\s+|لعبه\s+|لعبة\s+|برنامج\s+)?(.+)", t):
            target = ar_app(m[1])
            if ARABIC.search(target):
                return None  # the AI knows how it's spelled in English
            if target in SITES:
                control.open_url(SITES[target])
                return f"بفتح {target}."
            app = await asyncio.to_thread(control.find_app, target, "")
            if app:
                await asyncio.to_thread(control.launch_app, app)
                await on_step(f"Opening {app['name']}")
                return f"حاضر، بفتح {app['name']}."
            return None
        if m := re.fullmatch(r"(?:اقفل|اقفلي|قفل|قفلي|سكر|سكري|اغلق|اغلقي|طلع من)\s+(?:لعبه\s+|لعبة\s+|برنامج\s+)?(.+)", t):
            target = ar_app(m[1])
            if ARABIC.search(target):
                return None
            if await asyncio.to_thread(control.close_app, target):
                await on_step(f"Closed {target}")
                return f"قفلت {target}."
            return None
        return None

    async def vol_step(self, step: int) -> int:
        try:
            return await asyncio.to_thread(system.change_volume, step)
        except OSError:
            control.press("volup" if step > 0 else "voldown", abs(step) // 2)
            return (await asyncio.to_thread(system.volume)).get("level", 0)

    async def _window(self, target, action: str, on_step) -> dict:
        w = await asyncio.to_thread(system.window_action, target, action)
        await on_step(f"{action.replace('_', ' ').capitalize()}: {w.get('app') or w.get('title', '')[:30]}")
        return w

    async def _active(self):
        return next((w["id"] for w in await asyncio.to_thread(system.windows) if w["active"]), None)

    # ------------------------------------------------------------ the phone, from the PC
    def _phone_msgs(self, who: str = "") -> list:
        """Notifications from the apps you picked (calls aside)."""
        return [n for n in self.ctx.phone.find(who) if not n.get("call") or n["call"] == "missed"]

    def _read_msgs(self, items: list, ar: bool) -> str:
        if not items:
            if not self.ctx.phone.online() and not self.ctx.phone.notifs:
                return ("رابط الموبايل مش شغال. شغله من تطبيق Tether على الموبايل، الإعدادات، رابط الموبايل." if ar else
                        "Your phone link isn't on. Turn it on in the Tether phone app: Settings, Phone link.")
            return "مفيش رسايل جديدة." if ar else "No new messages."
        lines = [f"{n['title'] or n['app']}{' على ' + n['app'] if ar else ' on ' + n['app']}: {n['text'][:140].rstrip(' .!?؟')}" for n in items[:3]]
        more = len(items) - 3
        tail = (f" وفيه {more} كمان." if ar else f" And {more} more.") if more > 0 else ""
        return ". ".join(lines) + "." + tail

    async def _phone(self, cmd: dict, on_step, label: str):
        await self.ctx.phone.send(cmd)
        await on_step(label)

    async def instant_phone(self, t: str, on_step):
        ph = self.ctx.phone
        if re.fullmatch(r"who(?:'s| is) calling(?: me)?|who(?:'s| is) on the phone|who called(?: me)?", t):
            self.info = True
            if ph.call:
                return f"{ph.call['who']} is calling."
            missed = [n for n in ph.notifs if n.get("call") == "missed"]
            return f"Nobody's calling. Last missed call: {missed[0]['title']}." if missed else "Nobody's calling right now."
        if m := re.fullmatch(r"(decline|reject|ignore|hang up|end|cancel)(?: the| that| this)?(?: phone)? ?(?:call|it)?|(answer|accept|pick up)(?: the| that)?(?: phone)? ?(?:call|it|up)?", t):
            on_call = bool(ph.call) or any(n.get("call") == "active" for n in ph.notifs)
            if m[1] and not on_call and m[1] in ("end", "cancel", "ignore") and "call" not in t:
                return None
            action = "decline" if m[1] else "answer"
            if not on_call or (action == "answer" and not ph.call):
                return "Nobody's calling right now."
            await self._phone({"op": "call", "action": action}, on_step, "Phone: " + action)
            return ("Declined." if action == "decline" else "Answered on your phone.")
        if m := re.fullmatch(r"(?:read|check|show)(?: me)? (?:my |the )?(?:phone )?notifications(?: from (.+?))?|what(?:'s| are) (?:my |the )?(?:phone )?notifications", t):
            self.info = True
            return self._read_msgs(self._phone_msgs(m[1] or ""), False)
        if m := re.fullmatch(r"(?:put|set|switch|turn) (?:my |the )?phone (?:on |to )?(silent|vibrate|vibration|ring|ringer|normal|loud)(?: mode)?|(silence|mute) my phone|(unmute|unsilence) my phone", t):
            mode = "silent" if (m[1] == "silent" or m[2]) else "vibrate" if (m[1] or "").startswith("vibrat") else "normal"
            await self._phone({"op": "ringer", "mode": mode}, on_step, f"Phone: {mode}")
            return {"silent": "Your phone's on silent.", "vibrate": "Your phone's on vibrate.", "normal": "Your phone will ring again."}[mode] \
                + ("" if ph.online() else " It'll switch when the phone link is back.")
        if m := re.fullmatch(r"(?:turn )?(on|off) do not disturb(?: on my phone)?|(?:turn )?do not disturb (on|off)(?: on my phone)?", t):
            on = (m[1] or m[2]) == "on"
            await self._phone({"op": "dnd", "on": on}, on_step, f"Phone: do not disturb {'on' if on else 'off'}")
            return "Do not disturb is on." if on else "Do not disturb is off."
        if re.fullmatch(r"(?:what(?:'s| is) (?:my |the )?)?phone(?:'s)? battery(?: level)?|how much (?:battery|charge) (?:does |is )?(?:on )?my phone(?: have)?|is my phone charging", t):
            self.info = True
            st = ph.status
            if "battery" not in st:
                return "I can't see your phone yet. Turn on the phone link in the Tether phone app's settings."
            return f"Your phone is at {st['battery']} percent{', charging' if st.get('charging') else ''}."
        if m := re.fullmatch(r"(?:do i have |are there |any )(?:any )?(?:new )?(?:messages|texts|notifications)(?: from (.+?))?|read (?:me )?my (?:messages|texts)(?: from (.+?))?|what did (.+?) (?:say|send|text me)", t):
            self.info = True
            return self._read_msgs(self._phone_msgs(m[1] or m[2] or m[3] or ""), False)
        if m := re.fullmatch(r"(?:reply|answer|text back|respond) to (.+?)(?: saying| and say|:|,| that)\s+(.+)", t):
            hits = ph.find(m[1], "", need_reply=True)
            if not hits:
                return None   # the AI looks closer (or says why)
            await self._phone({"op": "reply", "key": hits[0]["key"], "text": m[2]}, on_step, f"Replying to {hits[0]['title']}")
            return f"Sent to {hits[0]['title']}."
        return None

    async def instant_phone_ar(self, t: str, on_step):
        ph = self.ctx.phone
        if re.fullmatch(r"(?:مين|من)\s+(?:اللي\s+)?(?:بيتصل|بيرن|اتصل|كلمني|بيكلمني)", t):
            self.info = True
            if ph.call:
                return f"{ph.call['who']} بيتصل."
            return "محدش بيتصل دلوقتي."
        if m := re.fullmatch(r"(ارفض|ارفضي|اقفل|اقفلي|كنسل|كنسلي|اقطع|اقطعي|رد|ردي|افتح|افتحي)\s+(?:على\s+)?(?:ال)?(?:مكالمه|مكالمة|تليفون|موبايل)", t):
            action = "answer" if m[1] in ("رد", "ردي", "افتح", "افتحي") else "decline"
            on_call = bool(ph.call) or any(n.get("call") == "active" for n in ph.notifs)
            if not on_call or (action == "answer" and not ph.call):
                return "محدش بيتصل دلوقتي."
            await self._phone({"op": "call", "action": action}, on_step, "Phone: " + action)
            return "رفضت المكالمة." if action == "decline" else "رديت على المكالمة من الموبايل."
        if m := re.fullmatch(r"(?:اقرالي|اقريلي|اقرا|اقري|وريني)\s+(?:ال)?(?:اشعارات|إشعارات|نوتيفيكيشن|نوتيفكيشن)(?:\s+(?:بتاعت|من)\s+(.+))?", t):
            self.info = True
            return self._read_msgs(self._phone_msgs(m[1] or ""), True)
        if m := re.fullmatch(r"(?:خلي|حط|حطي|خلّي|اعمل|اعملي)\s+(?:ال)?(?:موبايل|تليفون|فون|جوال)\s+(?:على\s+)?(?:ال)?(صامت|سايلنت|هزاز|فايبريشن|فيبريشن|عادي|رنه|رنة)|(?:اسكت|اكتم|اسكتي|اكتمي)\s+(?:ال)?(?:موبايل|تليفون|جوال)", t):
            w = m[1] or "صامت"
            mode = "silent" if w in ("صامت", "سايلنت") else "vibrate" if w in ("هزاز", "فايبريشن", "فيبريشن") else "normal"
            await self._phone({"op": "ringer", "mode": mode}, on_step, f"Phone: {mode}")
            return {"silent": "الموبايل بقى صامت.", "vibrate": "الموبايل على الهزاز.", "normal": "الموبايل هيرن تاني."}[mode]
        if re.fullmatch(r"(?:ال)?(?:موبايل|تليفون|جوال)\s+(?:فيه\s+)?(?:شحن|بطاريه|بطارية)\s*(?:كام|كم)?|(?:شحن|بطاريه|بطارية)\s+(?:ال)?(?:موبايل|تليفون|جوال)(?:\s+(?:كام|كم))?", t):
            self.info = True
            st = ph.status
            if "battery" not in st:
                return "مش شايفة الموبايل لسه. شغل رابط الموبايل من إعدادات تطبيق Tether."
            return f"الموبايل فيه {st['battery']} في المية{' وبيشحن' if st.get('charging') else ''}."
        if m := re.fullmatch(r"(?:في|فيه|في اي|فيه اي)\s+(?:رسايل|رسائل|مسجات)(?:\s+جديده|\s+جديدة)?|(?:اقرالي|اقريلي|اقرا)\s+(?:ال)?(?:رسايل|رسائل|مسجات)(?:\s+(?:بتاعت|من)\s+(.+))?|(?:حد|مين)\s+(?:بعتلي|كلمني|بعت)", t):
            self.info = True
            return self._read_msgs(self._phone_msgs(m[1] or ""), True)
        if m := re.fullmatch(r"(?:رد|ردي|ابعت|ابعتي)\s+(?:على|ل|لـ)\s*(.+?)\s+(?:وقول|وقوله|وقولها|وقولي|قول|قوله|قولها)\s+(.+)", t):
            hits = ph.find(m[1], "", need_reply=True)
            if not hits:
                return None
            await self._phone({"op": "reply", "key": hits[0]["key"], "text": m[2]}, on_step, f"Replying to {hits[0]['title']}")
            return f"بعت الرد لـ {hits[0]['title']}."
        return None

    async def instant_pc_day(self, t: str, on_step):
        """Your day on the PC, and gaming: play time, the graphics card, Game Bar clips, game mode."""
        act = self.ctx.activity
        if m := re.fullmatch(r"what (?:did|have) i (?:do|done|been doing)(?: on (?:the |my )?(?:pc|computer))?(?: (today|yesterday))?|(?:my |show )?screen ?time(?: (today|yesterday))?|how long (?:have i been|was i) on (?:the |my )?(?:pc|computer)(?: (today|yesterday))?|what did i work on(?: (today|yesterday))?", t):
            self.info = True
            return act.summary_text(m[1] or m[2] or m[3] or m[4] or "today")
        if m := re.fullmatch(r"how (?:long|much time) (?:have i (?:been|spent)|did i spend|was i) (?:on|in|using|playing) (.+?)(?: (today|yesterday))?", t):
            if not re.fullmatch(r"(?:the |my )?(?:pc|computer)", m[1]):
                self.info = True
                return act.summary_text(m[2] or "today", app=m[1])
        if re.fullmatch(r"how long (?:have i been|did i) play(?:ing|ed)?(?: today)?|how much did i play(?: today)?|what (?:games )?did i play(?: today)?", t):
            self.info = True
            p, d = act.playing(), act.day()
            if p:
                return f"You've been playing {p['name']} for {activity.fmt(p['minutes'] * 60)}."
            if d["games"]:
                return "Today: " + ", ".join(f"{n} for {activity.fmt(v)}" for n, v in d["games"][:3]) + "."
            return "No games today yet."
        if re.fullmatch(r"(?:what(?:'s| is) )?(?:my |the )?(?:gpu|graphics card|video card)(?:'s)? (?:temp|temperature|usage|load|stats|status)|how(?:'s| is) (?:my |the )?(?:gpu|graphics card)(?: doing)?|how hot is (?:my |the )?(?:gpu|graphics card)", t):
            self.info = True
            return await asyncio.to_thread(gpu.sentence)
        if re.fullmatch(r"clip (?:that|it|this)|record that|save (?:that|the last 30 seconds|a clip)|clip the last 30 seconds", t):
            await self._game_keys("win+alt+g", on_step, "Game Bar: record that")
            return "Clipped the last 30 seconds (Game Bar's “record that”: turn on background recording in Windows Settings, Gaming, Captures, if nothing was saved)."
        if m := re.fullmatch(r"(start|stop) (?:screen |game )?recording", t):
            await self._game_keys("win+alt+r", on_step, f"Game Bar: {m[1]} recording")
            return "Recording." if m[1] == "start" else "Recording saved to Videos, Captures."
        if re.fullmatch(r"(?:take a |grab a )?(?:game|in-game) screenshot|screenshot (?:the|this) game|capture (?:the|this) game", t):
            await self._game_keys("win+alt+printscreen", on_step, "Game Bar: screenshot")
            return "Screenshot saved to Videos, Captures."
        if m := re.fullmatch(r"(?:turn |switch )?(on|off) game mode|game mode (on|off)|(?:start|enable) game mode|(?:stop|end|disable) game mode", t):
            on = (m[1] or m[2]) == "on" if (m[1] or m[2]) else t.startswith(("start", "enable"))
            if on:
                await self.game_started({"name": act.game.get("name", ""), "since": time.time()}, manual=True)
                return "Game mode on: alerts and phone pop-ups wait until you're done (calls and reminders still come through)."
            await self.game_ended()
            return "Game mode off."
        return None

    async def instant_pc_day_ar(self, t: str, on_step):
        act = self.ctx.activity
        if m := re.fullmatch(r"(?:انا\s+)?(?:عملت|كنت بعمل)\s+(?:اي|ايه|إيه|ايش)\s*(?:على\s+(?:ال)?(?:كمبيوتر|بي سي|جهاز))?\s*(النهارده|النهاردة|اليوم|امبارح|إمبارح)?|(?:انا\s+)?قعدت\s+(?:قد\s+)?(?:اي|ايه|إيه|كام)\s*(?:ساعه|ساعة)?\s+على\s+(?:ال)?(?:كمبيوتر|بي سي|جهاز)(?:\s+(النهارده|النهاردة|اليوم|امبارح))?", t):
            self.info = True
            w = m[1] or m[2] or ""
            return act.summary_text("yesterday" if "مبارح" in w else "today", ar=True)
        if m := re.fullmatch(r"(?:انا\s+)?(?:قعدت|لعبت)\s+(?:قد\s+)?(?:اي|ايه|إيه|كام)\s*(?:ساعه|ساعة)?\s+(?:على|في)\s+(.+?)(?:\s+(?:النهارده|النهاردة|اليوم))?", t):
            self.info = True
            return act.summary_text("today", ar=True, app=m[1])
        if re.fullmatch(r"(?:انا\s+)?لعبت\s+(?:قد\s+)?(?:اي|ايه|إيه|كام)(?:\s+(?:النهارده|النهاردة|اليوم))?|(?:بقالي|بقالى)\s+(?:قد\s+)?(?:اي|ايه|كام)\s+بلعب", t):
            self.info = True
            p, d = act.playing(), act.day()
            if p:
                return f"بقالك {activity.fmt(p['minutes'] * 60, True)} بتلعب {p['name']}."
            if d["games"]:
                return "النهارده لعبت " + "، ".join(f"{n} {activity.fmt(v, True)}" for n, v in d["games"][:3]) + "."
            return "ما لعبتش حاجة النهارده."
        if re.fullmatch(r"(?:حراره|حرارة|درجة حرارة|درجه حراره)\s+(?:ال)?(?:كارت|كرت)\s+(?:ال)?(?:شاشه|شاشة)|(?:ال)?(?:كارت|كرت)\s+(?:ال)?(?:شاشه|شاشة)\s+(?:عامل|عاملة|عامله)\s+(?:ايه|اي|إيه)", t):
            self.info = True
            return await asyncio.to_thread(gpu.sentence, True)
        if re.fullmatch(r"(?:سجل|سجلي|احفظ|احفظي)\s+(?:اللي\s+فات|الكليب|كليب|اخر\s+30\s+ثانيه|آخر\s+30\s+ثانية)|كليب", t):
            await self._game_keys("win+alt+g", on_step, "Game Bar: record that")
            return "حفظت آخر 30 ثانية."
        if re.fullmatch(r"(?:صور|صوري|خد|خدي)\s+(?:ال)?(?:لعبه|لعبة|سكرين\s+(?:لل)?(?:لعبه|لعبة))", t):
            await self._game_keys("win+alt+printscreen", on_step, "Game Bar: screenshot")
            return "صورت اللعبة."
        if m := re.fullmatch(r"(شغل|شغلي|فعل|فعلي|اقفل|اقفلي|وقف|وقفي)\s+(?:وضع|مود)\s+(?:ال)?(?:العاب|ألعاب|لعب|جيمنج|جيمينج)", t):
            if m[1].startswith(("شغل", "فعل")):
                await self.game_started({"name": act.game.get("name", ""), "since": time.time()}, manual=True)
                return "وضع الألعاب اشتغل: التنبيهات هتستنى لحد ما تخلص، والمكالمات والتذكيرات هتوصلك."
            await self.game_ended()
            return "وضع الألعاب اتقفل."
        return None

    def _dictation(self, on: bool, lang: str) -> str:
        """Dictation: the PC's microphone types what you say into the window in front."""
        L = self.ctx.listener
        if not on:
            was = L.dictating
            L.stop_dictation("Dictation stopped.")
            if lang == "ar":
                return "وقفت الكتابة." if was else "مش بكتب حاجة دلوقتي."
            return "Dictation stopped." if was else "I wasn't dictating."
        if not L.start_dictation():
            return ("الإملاء محتاج محرك الكلام على الكمبيوتر: شغل «هاي نوفا» من الإعدادات مرة واحدة." if lang == "ar" else
                    "Dictation needs the PC's speech engine. Turn on Hey Nova in Settings once, then ask again.")
        return ("ماشي، بكتب كل اللي تقوله في الشباك اللي قدامك. قول «وقف الكتابة» لما تخلص." if lang == "ar" else
                "Dictating. Click where the text should go, then talk. Say “new line” for a new line, "
                "“scratch that” to delete the last bit, and “stop dictation” when you're done.")

    async def instant_system(self, t: str, on_step):
        """Mic, brightness, dark mode, windows, Settings pages and network, in English."""
        if r := await self.instant_phone(t, on_step):
            return r
        if r := await self.instant_pc_day(t, on_step):
            return r
        if re.fullmatch(r"(?:start |begin |turn on )?(?:dictation|dictating)(?: mode)?|dictate(?: for me| this)?|(?:start )?typ(?:e|ing) (?:what|everything|whatever) i (?:say|tell you)", t):
            return self._dictation(True, "en")
        if re.fullmatch(r"(?:stop|end|finish|turn off|quit) (?:the )?(?:dictation|dictating|typing)(?: mode)?", t):
            return self._dictation(False, "en")
        if m := re.fullmatch(r"(un)?mute (?:the |my )?(?:mic|microphone)|turn (on|off) (?:the |my )?(?:mic|microphone)|(?:mic|microphone) (on|off)", t):
            on = (not m[1]) if m[0].startswith(("mute", "unmute")) else (m[2] or m[3]) == "off"
            await asyncio.to_thread(system.set_mic_mute, on)
            return "Mic muted." if on else "Mic is on."
        if re.fullmatch(r"(?:is )?(?:my |the )?(?:mic|microphone) (?:muted|on|off)", t):
            self.info = True
            mm = await asyncio.to_thread(system.mic_muted)
            return "No microphone found." if mm is None else ("Your mic is muted." if mm else "Your mic is on.")
        if m := re.fullmatch(r"(?:set |put |turn )?(?:the |screen )?brightness (?:to |at )?(\d{1,3})(?: ?%| percent)?", t):
            try:
                lvl = await asyncio.to_thread(system.set_brightness, int(m[1]))
                return f"Brightness {lvl} percent."
            except RuntimeError as e:
                return f"I can't: {e}."
        if m := re.fullmatch(r"(?:turn (?:the )?brightness (up|down)|brightness (up|down)|(brighter)|(dimmer)|(?:make (?:it|the screen) )?(darker|brighter)|dim the screen)", t):
            up = bool(m[1] == "up" or m[2] == "up" or m[3] or m[5] == "brighter")
            cur = await asyncio.to_thread(system.brightness)
            if cur is None:
                return "This screen's brightness can't be changed from Windows. Use the monitor's buttons."
            lvl = await asyncio.to_thread(system.set_brightness, cur + (20 if up else -20))
            return f"Brightness {lvl} percent."
        if m := re.fullmatch(r"(?:turn |switch )?(?:on |to )?(dark|light) (?:mode|theme)(?: on)?|(?:enable|use) (dark|light) (?:mode|theme)|turn (off) dark mode|dark mode (off)", t):
            dark = (m[1] or m[2]) == "dark" if (m[1] or m[2]) else False
            await asyncio.to_thread(system.set_dark_mode, dark)
            return "Dark mode on." if dark else "Light mode on."
        if re.fullmatch(r"(?:show (?:me )?(?:the )?desktop|minimi[sz]e (?:all|everything)(?: windows)?|hide (?:all|everything)(?: windows)?|clear (?:the|my) screen)", t):
            await asyncio.to_thread(system.show_desktop)
            return "Here's the desktop."
        if m := re.fullmatch(r"(minimi[sz]e|maximi[sz]e|restore|snap) (?:this|it|the window|this window|the current window)(?: to the| to| on the)?(?: (left|right))?", t):
            hw = await self._active()
            if not hw:
                return "There's no window in front."
            act = {"mini": "minimize", "maxi": "maximize", "rest": "restore"}.get(m[1][:4]) or ("snap_" + (m[2] or "left"))
            w = await self._window(hw, act, on_step)
            return f"Done, {w.get('app') or 'the window'}."
        if (m := re.fullmatch(r"(?:open |show |go to )?(?:the |my )?(?:windows )?settings(?: for (.+))?|(?:open |show |go to )?(?:the |my )?(?:windows )?(.+?) settings", t))                 and (not (m[1] or m[2]) or system.settings_page(m[1] or m[2])):
            page = await asyncio.to_thread(system.open_settings, (m[1] or m[2] or ""))
            await on_step(f"Settings: {page}")
            return f"Opened {(m[1] or m[2]) + ' settings' if (m[1] or m[2]) else 'Settings'}."
        if m := re.fullmatch(r"snap (.+?) (?:to the |to |on the )?(left|right)", t):
            try:
                w = await self._window(m[1], "snap_" + m[2], on_step)
                return f"{w['app'] or m[1]} is on the {m[2]}."
            except LookupError:
                pass
        if m := re.fullmatch(r"(minimi[sz]e|maximi[sz]e|restore|focus(?: on)?|switch to|go to|bring up) (?:the )?(.+?)(?: window)?", t):
            act = {"mini": "minimize", "maxi": "maximize", "rest": "restore"}.get(m[1][:4], "focus")
            try:
                w = await self._window(m[2], act, on_step)
            except LookupError:
                return None  # not an open window: the next rules or the AI take it
            return {"focus": f"Here's {w['app'] or m[2]}.", "minimize": "Minimized.", "maximize": "Maximized.", "restore": "Restored."}[act]
        if re.fullmatch(r"(?:what|which) (?:windows|apps) (?:are|do i have) open|list (?:my |the |open )?windows|what(?:'s| is) open", t):
            self.info = True
            ws = await asyncio.to_thread(system.windows)
            names = list(dict.fromkeys(w["app"] or w["title"] for w in ws))
            return f"You have {self.join(names)} open." if names else "Nothing's open."
        if re.fullmatch(r"what(?:'s| is) my (?:local )?ip(?: address)?|(?:my )?ip address|am i (?:online|connected)(?: to the internet)?|(?:what|which) wi-?fi am i on|(?:is )?(?:the )?internet (?:working|connection|ok)", t):
            self.info = True
            n = await asyncio.to_thread(system.network)
            parts = [f"Your local IP is {n['ip']}" if n["ip"] else "No network address"]
            if n["wifi"]:
                parts.append(f"you're on Wi-Fi {n['wifi']}{' at ' + n['signal'] if n['signal'] else ''}")
            elif n["adapters"]:
                parts.append(f"you're on {n['adapters'][0]['name']}")
            parts.append("the internet works" if n["online"] else "the internet is down")
            return ", ".join(parts) + "."
        return None

    async def instant_system_ar(self, t: str, on_step):
        """The same controls in Arabic."""
        if r := await self.instant_phone_ar(t, on_step):
            return r
        if r := await self.instant_pc_day_ar(t, on_step):
            return r
        if re.fullmatch(r"(?:ابدأ|ابدا|ابدئي|شغل|شغلي)?\s*(?:ال)?(?:إملاء|املاء)|اكتب(?:ي)?(?:\s+لي|\s+ليا)?\s+(?:اللي|كل اللي|الكلام اللي)\s+(?:ب|ه|هـ)?(?:قول|اقول|أقول|قوله|اقوله|أقوله|بقوله|هقوله)", t):
            return self._dictation(True, "ar")
        if re.fullmatch(r"(?:وقف|وقفي|اوقف|أوقف|بطل|بطلي|خلص|خلصي|انهي|أنهي)\s+(?:ال)?(?:كتابه|كتابة|املاء|إملاء)", t):
            return self._dictation(False, "ar")
        if m := re.fullmatch(r"(اكتم|اقفل|اقفلي|افتح|افتحي|شغل|شغلي)\s+(?:ال)?(?:مايك|ميكروفون|مايكروفون)", t):
            on = m[1] in ("اكتم", "اقفل", "اقفلي")
            await asyncio.to_thread(system.set_mic_mute, on)
            return "قفلت المايك." if on else "المايك اشتغل."
        if m := re.fullmatch(r"(?:خلي|اعمل|ظبط|اضبط)?\s*(?:ال)?(?:سطوع|اضاءه|اضاءة|اضائه)\s+(?:الشاشه\s+|الشاشة\s+)?(?:على|علي)?\s*(\d{1,3})(?:\s*(?:في المي[هة]|%))?", t):
            try:
                lvl = await asyncio.to_thread(system.set_brightness, int(m[1]))
                return f"السطوع بقى {lvl} في المية."
            except RuntimeError:
                return "الشاشة دي مش بتتظبط من الويندوز، ظبطها من زراير الشاشة."
        if m := re.fullmatch(r"(علي|على|ارفع|زود|وطي|وطّي|قلل|نزل)\s+(?:ال)?(?:سطوع|اضاءه|اضاءة|اضائه)", t):
            cur = await asyncio.to_thread(system.brightness)
            if cur is None:
                return "الشاشة دي مش بتتظبط من الويندوز، ظبطها من زراير الشاشة."
            lvl = await asyncio.to_thread(system.set_brightness, cur + (20 if m[1] in ("علي", "على", "ارفع", "زود") else -20))
            return f"السطوع بقى {lvl} في المية."
        if m := re.fullmatch(r"(شغل|شغلي|فعل|فعلي|اعمل|حول\s+لل?|اقفل|اقفلي|الغي|وقف)\s*(?:ال)?(?:دارك مود|وضع (?:ال)?(?:داكن|ليلي|مظلم)|لايت مود|وضع (?:ال)?(?:فاتح|نهاري))", t):
            light = "لايت" in t or "فاتح" in t or "نهاري" in t
            off = m[1] in ("اقفل", "اقفلي", "الغي", "وقف")
            dark = (not light) != off
            await asyncio.to_thread(system.set_dark_mode, dark)
            return "شغلت الدارك مود." if dark else "رجعت الوضع الفاتح."
        if re.fullmatch(r"(?:صغر|صغري|خبي|اخفي)\s+(?:كل\s+)?(?:حاجه|حاجة|الشبابيك|النوافذ|كله)|(?:وريني|اظهر|اظهري|روح على|روحي على)\s+(?:ال)?(?:ديسكتوب|سطح المكتب)", t):
            await asyncio.to_thread(system.show_desktop)
            return "ده سطح المكتب."
        if m := re.fullmatch(r"(?:افتح|افتحي|وريني)?\s*(?:ال)?(?:اعدادات|إعدادات|سيتنجز|ستنجز)\s*(?:ال)?(.*)", t):
            page = AR_SETTINGS.get(m[1].strip(), m[1].strip()) if m[1].strip() else ""
            if ARABIC.search(page):
                page = ""
            await asyncio.to_thread(system.open_settings, page)
            return "فتحت الإعدادات."
        if m := re.fullmatch(r"(صغر|صغري|كبر|كبري|روح على|روحي على|حولني على|حولني ل|افتحلي نافذة|وريني)\s+(.+)", t):
            target = ar_app(m[2])
            if ARABIC.search(target):
                return None
            act = "minimize" if m[1].startswith("صغر") else "maximize" if m[1].startswith("كبر") else "focus"
            try:
                await self._window(target, act, on_step)
            except LookupError:
                return None
            return {"minimize": "صغرته.", "maximize": "كبرته.", "focus": f"ده {target}."}[act]
        if re.fullmatch(r"(?:ايه|إيه|ايش|وش)?\s*(?:ال)?(?:اي بي|آي بي|ip)\s*(?:بتاعي|حقي)?|(?:انا|أنا)?\s*(?:متصل|واصل)\s*(?:بالنت|بالانترنت)?|(?:ال)?(?:نت|انترنت)\s+(?:شغال|واقع|فاصل)", t):
            self.info = True
            n = await asyncio.to_thread(system.network)
            net = "النت شغال" if n["online"] else "النت فاصل"
            return f"{net}، والآي بي بتاعك {n['ip'] or 'مش متاح'}" + (f"، وانت على واي فاي {n['wifi']}." if n["wifi"] else ".")
        return None

    @staticmethod
    def join(items: list) -> str:
        items = list(items)
        return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else "nothing"

    # ------------------------------------------------------------ routines
    async def run_routine(self, r: dict, on_step, emit=None, device: str = "phone") -> str:
        """Runs each step in order. "say ..." lines and answers are spoken as they happen; actions are silent."""
        said = []

        async def out(text):
            said.append(text)
            if emit:
                await emit(text)

        async def quiet(_):
            pass

        for step in r["steps"]:
            s = step.strip()
            if m := re.fullmatch(r"say (.+)", s, re.I):
                await out(m[1])
                continue
            if m := re.fullmatch(r"wait (\d+(?:\.\d+)?)\s*(?:s|secs?|seconds?)?", s, re.I):
                await asyncio.sleep(min(float(m[1]), 600))
                continue
            await on_step(s[:48])
            try:
                reply = await self.instant(s, quiet, device=device, in_routine=True)
                if reply is None and emit:
                    ch = Chunker(out)
                    await self.ask_ai(s, device, quiet, ch.feed)
                    await ch.flush()
                elif reply is None:
                    reply, _ = await self.ask_ai(s, device, quiet, quiet)
                    said.append(reply)
                elif self.info:
                    await out(reply)
            except Exception as e:
                await out(f"The step {s} didn't work: {e}")
        return " ".join(said) or f"{r['name']} is done."

    async def run_routine_background(self, r: dict):
        async def step(_):
            pass
        text = await self.run_routine(r, step)
        await self.notify(text, "routine", f"Routine: {r['name']}", toast=False)

    # ------------------------------------------------------------ routines that start by themselves
    async def _check_auto_routines(self):
        now = datetime.now()
        hm, today, wd = now.strftime("%H:%M"), now.strftime("%Y-%m-%d"), now.weekday()
        for r in load_routines():
            if r.get("at") != hm:
                continue
            days = r.get("days", "daily")
            if (days == "weekdays" and wd >= 5) or (days == "weekends" and wd < 5):
                continue
            key = "at:" + r["name"]
            if self.auto_fired.get(key) == today:
                continue
            self.auto_fired[key] = today
            asyncio.create_task(self.run_routine_background(r))

    async def app_opened(self, info: dict):
        """An app or game came to the front: run routines set to start with it (once each time it's opened)."""
        import apps
        have = apps.norm(info.get("app", "")) + " " + apps.norm(info.get("exe", ""))
        for r in load_routines():
            want = apps.norm(r.get("app", ""))
            if not want:
                continue
            hit = want in have or want == apps.initials(info.get("app", "")) \
                or apps.score(r["app"], {"name": info.get("app", ""), "kind": "exe", "exe": info.get("exe", "")}) >= 0.8
            key = "app:" + r["name"]
            if hit and self.auto_fired.get(key) != info.get("pid"):
                self.auto_fired[key] = info.get("pid")
                asyncio.create_task(self.run_routine_background(r))

    # ------------------------------------------------------------ game mode
    async def game_started(self, g: dict, manual: bool = False):
        a = self.ctx.cfg["assistant"]
        if self.gaming or not (manual or a.get("game_mode", True)):
            return
        self.gaming, self.game, self.held, self.game_restore = True, g, [], {}
        print(f"[nova] game mode: {g.get('name')}")
        for b in list(self.brains.values()):     # give the game the memory the AI was using
            if b.running() and not b.lock.locked():
                await b.stop()
        ph = self.ctx.phone
        if a.get("game_dnd") and ph.online() and not ph.status.get("dnd"):
            await ph.send({"op": "dnd", "on": True})
            self.game_restore["dnd"] = True
        if a.get("game_power"):
            try:
                old = await asyncio.to_thread(system.power_plan)
                if old and await asyncio.to_thread(system.set_power_plan, "high"):
                    self.game_restore["power"] = old
            except Exception as e:
                print(f"[nova] power plan: {e}")
        await self.ctx.broadcast({"type": "game", "game": self.game_public()})

    async def game_ended(self, g: dict = None):
        if not self.gaming:
            return
        g = g or self.game
        self.gaming = False
        played = g.get("played") or time.time() - g.get("since", time.time())
        if self.game_restore.get("dnd"):
            await self.ctx.phone.send({"op": "dnd", "on": False})
        if self.game_restore.get("power"):
            await asyncio.to_thread(system.set_power_plan, self.game_restore["power"])
        held, self.held, self.game = self.held, [], {}
        await self.ctx.broadcast({"type": "game", "game": {}})
        parts = []
        msgs = [n for n in held if isinstance(n, dict) and n.get("title") is not None]
        if msgs:
            who = []
            for n in msgs:
                w = n.get("title") or n.get("app")
                if w and w not in who:
                    who.append(w)
            parts.append(f"{len(msgs)} message{'s' * (len(msgs) != 1)} came in, from {', '.join(who[:4])}")
        alerts = [h["text"] for h in held if isinstance(h, dict) and h.get("kind")]
        if alerts:
            parts.append("; ".join(alerts[:3]))
        if parts or played > 600:
            text = (f"You played {g['name']} for {activity.fmt(played)}." if g.get("name")
                    else f"Game mode was on for {activity.fmt(played)}.")
            if parts:
                text += " While you played: " + ". ".join(parts) + "."
            await self.notify(text, "game", "Game over", toast=False)
        asyncio.get_running_loop().call_later(20, lambda: asyncio.ensure_future(self.prewarm()))

    def game_public(self) -> dict:
        g = self.game
        return {"name": g.get("name", ""), "since": g.get("since", 0)} if self.gaming else {}

    async def _game_keys(self, combo: str, on_step, label: str):
        await on_step(label)
        await asyncio.to_thread(control.press, combo)

    # ------------------------------------------------------------ phone helpers
    async def ring_phone(self):
        await self.ctx.broadcast({"type": "ring"})
        await self.ctx.push("Find my phone", "Your PC is looking for this phone.", tags=["loud_sound"], priority=5)

    async def screenshot_to_phone(self):
        from PIL import ImageGrab
        img = await asyncio.to_thread(ImageGrab.grab, None, False, True)
        buf = io.BytesIO()
        await asyncio.to_thread(img.save, buf, "PNG")
        cid = secrets.token_hex(5)
        (config.CLIPS_DIR / f"{cid}.png").write_bytes(buf.getvalue())
        await self.ctx.add_clip({"id": cid, "kind": "image", "source": "pc", "hash": cid, "w": img.width, "h": img.height})
        await self.ctx.push("Screenshot", "From your PC. Open Tether to save it.", tags=["camera"], click=self.ctx.base_url() + "/#sync")

    # ------------------------------------------------------------ briefing
    def pc_sentence(self) -> str:
        s = control.stats()
        top = control.processes(1)
        out = f"CPU is at {round(s['cpu'])} percent and memory at {round(s['ram'])} percent"
        if s.get("disk_free") is not None:
            out += f", with {round(s['disk_free'] / 1e9)} gigabytes free on your main drive"
        out += "."
        if top:
            out += f" The biggest app right now is {top[0]['name'].rsplit('.', 1)[0]}."
        if s.get("battery"):
            b = s["battery"]
            out += f" Battery {round(b['percent'])} percent{', charging' if b['plugged'] else ''}."
        return out

    async def briefing(self) -> str:
        user = self.ctx.cfg["assistant"].get("user_name", "").strip()
        parts = [f"Good {part_of_day()}{', ' + user if user else ''}. It's {spoken_time()} on {datetime.now().strftime('%A')}."]
        try:
            parts.append(weather_sentence(await weather(self.ctx.cfg["assistant"].get("location", ""))))
        except Exception:
            pass
        parts.append(self.pc_sentence())
        since = self.last_briefing or time.time() - 12 * 3600
        evs = [e for e in self.ctx.bridge.events if e["ts"] > since]
        done = [e for e in evs if e["kind"] == "done"]
        if done:
            projects = sorted({e["title"].split("·")[-1].strip() for e in done if "·" in e["title"]})
            parts.append(f"Claude finished {plural(len(done), 'task')}" + (f" in {', '.join(projects[:3])}." if projects else "."))
        if self.ctx.bridge.pending:
            parts.append(f"Claude is waiting for your approval on {plural(len(self.ctx.bridge.pending), 'thing')}.")
        soon = [r for r in self.reminders if r["due"] - time.time() < 12 * 3600]
        if soon:
            parts.append(f"You have {plural(len(soon), 'reminder')} coming up, the next at {soon[0]['when_spoken']}: {soon[0]['text']}.")
        todo = load_lists().get("to-do", [])
        if todo:
            parts.append(f"And {plural(len(todo), 'thing')} on your to-do list.")
        self.last_briefing = time.time()
        return " ".join(parts)

    # ------------------------------------------------------------ reminders
    async def add_reminder(self, text: str, due: float, repeat: str = "", kind: str = "reminder") -> dict:
        r = {"id": secrets.token_hex(4), "text": text.strip().rstrip("."), "due": due, "repeat": repeat, "kind": kind,
             "when_spoken": spoken_time(due)}
        self.reminders.append(r)
        self.reminders.sort(key=lambda x: x["due"])
        self.ctx.save_state()
        await self.ctx.broadcast({"type": "reminders", "reminders": self.reminders})
        return r

    async def cancel_reminder(self, rid: str) -> bool:
        before = len(self.reminders)
        self.reminders = [r for r in self.reminders if r["id"] != rid]
        self.ctx.save_state()
        await self.ctx.broadcast({"type": "reminders", "reminders": self.reminders})
        return len(self.reminders) < before

    async def _fire_reminders(self):
        now = time.time()
        due = [r for r in self.reminders if r["due"] <= now]
        if not due:
            return
        keep = [r for r in self.reminders if r["due"] > now]
        for r in due:
            if r.get("repeat"):
                nxt = datetime.fromtimestamp(r["due"]) + timedelta(days=1)
                while nxt.timestamp() <= now or (r["repeat"] == "weekdays" and nxt.weekday() >= 5):
                    nxt += timedelta(days=1)
                keep.append({**r, "due": nxt.timestamp(), "when_spoken": spoken_time(nxt.timestamp())})
        self.reminders = sorted(keep, key=lambda x: x["due"])
        self.ctx.save_state()
        await self.ctx.broadcast({"type": "reminders", "reminders": self.reminders})
        for r in due:
            timer = r.get("kind") == "timer"
            text = (r["text"][0].upper() + r["text"][1:] + ".") if timer else f"Reminder: {r['text']}."
            await self.notify(text, "reminder", "Timer" if timer else "Reminder",
                              push_title="Timer" if timer else "Reminder", tags=["alarm_clock"])

    # ------------------------------------------------------------ proactive alerts
    async def _check_alerts(self):
        a = self.ctx.cfg["assistant"]
        al = a.get("alerts", {})
        st = self.alert_state
        s = await asyncio.to_thread(control.stats)
        now = time.time()
        if al.get("battery", True) and s.get("battery"):
            b = s["battery"]
            if b["plugged"] or b["percent"] > 25:
                st.pop("battery", None)
            elif b["percent"] <= 20 and st.get("battery", 100) > 20 or b["percent"] <= 10 and st.get("battery", 100) > 10:
                st["battery"] = b["percent"]
                await self.notify(f"Heads up, the battery is at {round(b['percent'])} percent. You might want to plug in.",
                                  "alert", "Battery", push_title="PC battery low", tags=["battery"])
        if al.get("disk", True) and s.get("disk_free") is not None and s["disk_free"] < 5e9 and now - st.get("disk", 0) > 86400:
            st["disk"] = now
            await self.notify(f"Your main drive is almost full: only {s['disk_free'] / 1e9:.1f} gigabytes left.",
                              "alert", "Disk space", push_title="PC disk almost full", tags=["floppy_disk"])
        if al.get("cpu", True):
            st["cpu_hot"] = st.get("cpu_hot", 0) + 1 if s["cpu"] > 90 else 0
            if st["cpu_hot"] >= 8 and now - st.get("cpu", 0) > 1800:
                st["cpu"] = now
                top = await asyncio.to_thread(control.top_cpu)
                await self.notify(f"Your CPU has been above 90 percent for over a minute{', mostly ' + top if top else ''}.",
                                  "alert", "CPU", toast=False)

    async def _check_downloads(self):
        if not self.ctx.cfg["assistant"].get("alerts", {}).get("downloads", True):
            return
        d = Path(self.ctx.cfg["assistant"].get("downloads_dir") or Path.home() / "Downloads")
        try:
            files = {p.name: p.stat().st_size for p in d.iterdir() if p.is_file()}
        except OSError:
            files = {}  # no folder yet: what appears in it later is new, so announce it
        st = self.alert_state
        partial = (".crdownload", ".part", ".tmp", ".download", ".opdownload", ".partial")
        if "dl_seen" not in st:
            st["dl_seen"], st["dl_wait"] = set(files), {}
            return
        for name, size in files.items():
            if name in st["dl_seen"] or name.lower().endswith(partial) or name.startswith((".", "~")) or name.lower() == "desktop.ini":
                continue
            prev = st["dl_wait"].get(name)
            if prev is not None and prev == size and size > 0:   # size stable for one check = finished
                st["dl_seen"].add(name)
                st["dl_wait"].pop(name, None)
                await self.notify(f"Your download finished: {Path(name).stem[:60]}.", "alert", "Download", toast=False)
            else:
                st["dl_wait"][name] = size
        st["dl_seen"] &= set(files)

    async def _check_auto_briefing(self):
        bt = (self.ctx.cfg["assistant"].get("briefing_time") or "").strip()
        if not re.fullmatch(r"\d{1,2}:\d{2}", bt):
            return
        hh, mm = (int(x) for x in bt.split(":"))
        now = datetime.now()
        start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        today = now.strftime("%Y-%m-%d")
        if self.auto_briefing_day != today and start <= now < start + timedelta(hours=2):
            self.auto_briefing_day = today
            text = await self.briefing()
            await self.notify(text, "briefing", "Daily briefing", push_title="Your briefing", tags=["sunrise"], toast=False)

    async def loop(self):
        """Fires reminders, watches for things worth telling you about, and closes idle AI processes."""
        tick = 0
        while True:
            await asyncio.sleep(2)
            tick += 1
            try:
                await self._fire_reminders()
                if tick % 15 == 1:
                    await self._check_auto_routines()
                if tick % 30 == 0 and self.light():
                    await asyncio.to_thread(self.ctx.listener.unload_if_idle)
                if tick % 3 == 0:
                    await self._check_downloads()
                if tick % 5 == 0:
                    await self._check_alerts()
                    await self._check_auto_briefing()
                if tick % 900 == 0:  # every 30 minutes: rescan apps and games if the index is 6 hours old
                    import apps
                    apps.refresh_in_background()
            except Exception as e:
                print(f"[nova] {e}")
            idle = float(self.ctx.cfg["assistant"].get("idle_minutes", 30)) * 60
            for b in list(self.brains.values()):
                if b.running() and not b.lock.locked() and time.time() - b.last_used > idle:
                    await b.stop()  # a fresh conversation next time...
                    if b.model in self.warm_models():
                        asyncio.create_task(b.warm())  # ...that's already booted
