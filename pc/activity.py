"""What you do on the PC, kept on this PC only (data/activity.json).

Every 5 seconds it looks at the window in front (a few microseconds of work): which app, whether it's a game, and
whether you're at the PC at all. That gives "what did I do today?", "how long have I been playing?", routines that
start when an app opens, and game mode. Nothing leaves the PC; only app names and minutes are kept, 14 days.
"""
import ctypes
import json
import os
import re
import threading
import time
from ctypes import wintypes
from datetime import datetime, timedelta

import psutil

import config

PATH = config.DATA_DIR / "activity.json"
TICK = 5
AWAY_AFTER = 300            # no keyboard or mouse for 5 minutes: you're away (unless a game is in front)
GAME_START = 15             # a game counts after 15 s in front (launchers and splash screens come and go)
GAME_END = 300              # ...and ends when it closes, or after 5 minutes in other windows
KEEP_DAYS = 14

NAMES = {
    "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox", "opera": "Opera", "brave": "Brave", "code": "VS Code",
    "explorer": "File Explorer", "discord": "Discord", "spotify": "Spotify", "steam": "Steam", "steamwebhelper": "Steam",
    "windowsterminal": "Terminal", "devenv": "Visual Studio", "winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint",
    "outlook": "Outlook", "olk": "Outlook", "obs64": "OBS", "vlc": "VLC", "notepad": "Notepad", "whatsapp": "WhatsApp",
    "telegram": "Telegram", "epicgameslauncher": "Epic Games", "tether": "Tether", "robloxstudiobeta": "Roblox Studio",
    "robloxplayerbeta": "Roblox", "blender": "Blender", "photoshop": "Photoshop", "ms-teams": "Teams", "zoom": "Zoom",
}
NOT_GAMES = {"explorer", "chrome", "msedge", "firefox", "opera", "brave", "vlc", "mpc-hc64", "potplayermini64", "code",
             "obs64", "steam", "steamwebhelper", "epicgameslauncher", "discord", "applicationframehost", "searchhost",
             "lockapp", "shellexperiencehost", "startmenuexperiencehost", "textinputhost", "tether", "python", "pythonw",
             "zoom", "ms-teams", "spotify", "devenv", "robloxstudiobeta", "blender", "photoshop", "winword", "excel",
             "powerpnt", "whatsapp", "telegram", "windowsterminal", "notepad", "taskmgr", "msedgewebview2", ""}
GAME_PATH = re.compile(r"steamapps|epic games|\\games\\|\\game\\|gog galaxy|riot games|ubisoft|ea games|electronic arts|"
                       r"xboxgames|battle\.net|rockstar games|crack|fitgirl|dodi|roblox", re.I)

user32 = ctypes.windll.user32


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


def idle_seconds() -> float:
    li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO))
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    return max(0, (ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


def _fullscreen(hwnd) -> bool:
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return False
    mi = MONITORINFO(ctypes.sizeof(MONITORINFO))
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def fmt(secs: float, ar: bool = False) -> str:
    m = int(round(secs / 60))
    if ar:
        if m < 1:
            return "أقل من دقيقة"
        h, mm = divmod(m, 60)

        def ar_count(n, one, two, few):
            return one if n == 1 else two if n == 2 else f"{n} {few}" if 3 <= n <= 10 else f"{n} {one}"
        parts = ([ar_count(h, "ساعة", "ساعتين", "ساعات")] if h else []) + ([ar_count(mm, "دقيقة", "دقيقتين", "دقايق")] if mm else [])
        return " و".join(parts)
    if m < 1:
        return "under a minute"
    h, mm = divmod(m, 60)
    parts = ([f"{h} hour{'s' * (h != 1)}"] if h else []) + ([f"{mm} minute{'s' * (mm != 1)}"] if mm else [])
    return " and ".join(parts)


class Activity:
    """Call start(on_app, on_game). on_app(info) when a new app (process) comes to the front;
    on_game(True/False, info) when a game starts or ends. Both run on the watcher thread: keep them quick."""

    def __init__(self, enabled=lambda: True):
        self.enabled = enabled
        self.lock = threading.Lock()
        try:
            self.data = json.loads(PATH.read_text("utf-8"))
        except Exception:
            self.data = {}
        self.data.setdefault("days", {})
        self.now: dict = {}               # the app in front: {"app", "exe", "pid", "game", "title", "since"}
        self.game: dict = {}              # the game being played: {"name", "pid", "since", "last_front"}
        self.game_dirs: list = []
        self.game_dirs_t = 0.0
        self._exe_cache: dict = {}
        self._dirty = 0
        self.on_app = None
        self.on_game = None
        self.thread = None

    # ------------------------------------------------------------ watching
    def start(self, on_app=None, on_game=None):
        self.on_app, self.on_game = on_app, on_game
        if not self.thread:
            self.thread = threading.Thread(target=self._run, name="tether-activity", daemon=True)
            self.thread.start()

    def _run(self):
        tick = 0
        while True:
            time.sleep(TICK)
            tick += 1
            try:
                self._tick()
            except Exception as e:
                print(f"[activity] {e}")
            if tick % 60 == 0 or self._dirty >= 120:
                self.save()

    def _exe(self, pid: int):
        hit = self._exe_cache.get(pid)
        if hit:
            return hit
        try:
            p = psutil.Process(pid)
            exe, name = p.exe(), p.name().rsplit(".", 1)[0].lower()
        except psutil.Error:
            return "", ""
        if len(self._exe_cache) > 300:
            self._exe_cache.clear()
        self._exe_cache[pid] = (exe, name)
        return exe, name

    def _game_name(self, exe: str):
        """The game's name from the app index when its exe is inside a game you have (Steam, Epic, game folders)."""
        if time.time() - self.game_dirs_t > 3600:
            self.game_dirs_t = time.time()
            try:
                import apps
                self.game_dirs = sorted(((os.path.normcase(a["path"]).rstrip("\\") + "\\", a["name"]) for a in apps.all_apps()
                                         # learned apps are any program you taught her (Notepad too): only
                                         # the ones that live in a game folder count as games
                                         if a.get("path") and (a.get("kind") in ("steam", "epic") or
                                                               (a.get("kind") == "learned" and GAME_PATH.search(a["path"] + "\\")))),
                                        key=lambda x: -len(x[0]))
            except Exception:
                self.game_dirs = []
        e = os.path.normcase(exe)
        for d, name in self.game_dirs:
            if e.startswith(d):
                return name
        return None

    def _tick(self):
        if not self.enabled():
            return
        hwnd = user32.GetForegroundWindow()
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe, name = self._exe(pid.value) if pid.value else ("", "")
        title = _title(hwnd)[:120] if hwnd else ""
        game_name = self._game_name(exe) if exe else None
        is_game = bool(game_name) or (name not in NOT_GAMES and _fullscreen(hwnd) and bool(GAME_PATH.search(exe)))
        label = game_name or NAMES.get(name) or (title.split(" - ")[-1].strip() if name == "applicationframehost" else "") \
            or (title[:40] if is_game and title else name.capitalize())
        away = idle_seconds() > AWAY_AFTER and not is_game and not self.game
        now = time.time()
        if pid.value and pid.value != self.now.get("pid"):
            self.now = {"app": label, "exe": name, "pid": pid.value, "game": is_game, "title": title, "since": now}
            if self.on_app and label:
                self.on_app(dict(self.now))
        # the game you're playing (it keeps counting while you alt-tab for a bit)
        if is_game:
            if not self.game or self.game["pid"] != pid.value:
                if self.game.get("started"):
                    self._end_game()
                self.game = {"name": label, "pid": pid.value, "since": now, "last_front": now, "started": False}
            self.game["last_front"] = now
            if not self.game["started"] and now - self.game["since"] >= GAME_START:
                self.game["started"] = True
                if self.on_game:
                    self.on_game(True, dict(self.game))
        elif self.game and (not psutil.pid_exists(self.game["pid"]) or now - self.game["last_front"] > GAME_END):
            if self.game.get("started"):
                self._end_game()
            self.game = {}
        if away or not label:
            return
        with self.lock:
            day = self.data["days"].setdefault(datetime.now().strftime("%Y-%m-%d"), {"apps": {}, "games": {}, "first": "", "last": ""})
            day["apps"][label] = day["apps"].get(label, 0) + TICK
            if is_game:
                day["games"][label] = day["games"].get(label, 0) + TICK
            hm = datetime.now().strftime("%H:%M")
            day["first"] = day["first"] or hm
            day["last"] = hm
            self._dirty += 1

    def _end_game(self):
        g = dict(self.game)
        g["played"] = time.time() - g["since"]
        if self.on_game:
            self.on_game(False, g)

    def save(self):
        with self.lock:
            days = self.data["days"]
            cutoff = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
            for k in [k for k in days if k < cutoff]:
                del days[k]
            self._dirty = 0
            tmp = PATH.with_suffix(".tmp")
            try:
                PATH.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(self.data, ensure_ascii=False), "utf-8")
                tmp.replace(PATH)
            except OSError as e:
                print(f"[activity] {e}")

    def forget(self):
        with self.lock:
            self.data["days"] = {}
        self.save()

    # ------------------------------------------------------------ asking
    def day(self, when: str = "today") -> dict:
        d = datetime.now() - timedelta(days=1 if when == "yesterday" else 0)
        key = d.strftime("%Y-%m-%d")
        with self.lock:
            day = json.loads(json.dumps(self.data["days"].get(key, {"apps": {}, "games": {}, "first": "", "last": ""})))
        apps = sorted(day["apps"].items(), key=lambda x: -x[1])
        games = sorted(day["games"].items(), key=lambda x: -x[1])
        return {"date": key, "total": sum(v for _, v in apps), "apps": apps, "games": games,
                "first": day["first"], "last": day["last"]}

    def week(self) -> dict:
        totals, games = {}, {}
        with self.lock:
            for k, day in self.data["days"].items():
                if k >= (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d"):
                    for a, v in day["apps"].items():
                        totals[a] = totals.get(a, 0) + v
                    for a, v in day["games"].items():
                        games[a] = games.get(a, 0) + v
        return {"apps": sorted(totals.items(), key=lambda x: -x[1]), "games": sorted(games.items(), key=lambda x: -x[1])}

    def playing(self) -> dict:
        g = self.game
        return {"name": g["name"], "minutes": round((time.time() - g["since"]) / 60)} if g.get("started") else {}

    def public(self) -> dict:
        d = self.day()
        return {"total": d["total"], "apps": d["apps"][:8], "games": d["games"][:5], "first": d["first"],
                "now": self.now.get("app", ""), "playing": self.playing()}

    def summary_text(self, when: str = "today", ar: bool = False, app: str = "") -> str:
        d = self.day(when)
        if app:
            a = app.lower()
            hit = next(((n, v) for n, v in d["apps"] if a in n.lower() or n.lower() in a), None)
            if not hit:
                return (f"ما استخدمتش {app} {'امبارح' if when == 'yesterday' else 'النهارده'}." if ar
                        else f"You haven't used {app} {when}.")
            return f"قعدت على {hit[0]} {fmt(hit[1], True)}." if ar else f"{hit[0]}: {fmt(hit[1])} {when}."
        if not d["apps"]:
            return "لسه مفيش حاجة متسجلة النهارده." if ar else f"Nothing recorded {when} yet."
        top = d["apps"][:4]
        if ar:
            s = f"قعدت على الكمبيوتر {fmt(d['total'], True)}"
            s += (f" من الساعة {d['first']}" if d["first"] else "") + ". "
            s += "أكتر حاجة: " + "، ".join(f"{n} {fmt(v, True)}" for n, v in top) + "."
            if d["games"]:
                s += " ولعبت " + "، ".join(f"{n} {fmt(v, True)}" for n, v in d["games"][:3]) + "."
            return s
        s = f"You've been on the PC for {fmt(d['total'])} {when}" + (f", starting at {d['first']}" if d["first"] else "") + ". "
        s += "Mostly " + ", ".join(f"{n} ({fmt(v)})" for n, v in top) + "."
        if d["games"]:
            s += " Games: " + ", ".join(f"{n} for {fmt(v)}" for n, v in d["games"][:3]) + "."
        return s
