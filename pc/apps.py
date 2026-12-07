"""Finds every app and game on this PC so "open rdr2" just works.

Sources, merged into one index (cached in the data folder, refreshed in the background):
  - the Start menu (normal and Store apps)
  - Steam libraries (every library folder, launched through Steam)
  - Epic Games manifests
  - a scan of every fixed drive for game folders (cracked, portable or copied games), picking the
    real game .exe in each folder
  - programs Nova launched by path before ("learned")

Matching understands nicknames and initials ("rdr2" = Red Dead Redemption 2, "gta 5" = Grand Theft
Auto V, "cs2", "red dead 2") and drive labels ("the crack games drive" = E:).
"""
import ctypes
import difflib
import json
import math
import os
import re
import string
import subprocess
import threading
import time
from pathlib import Path

import config

INDEX_PATH = config.DATA_DIR / "apps_index.json"
NO_WINDOW = 0x08000000

_lock = threading.Lock()
_state = {"t": 0.0, "apps": [], "scanning": False, "loaded": False}

NUM_WORDS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
             "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12"}
ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10", "xi": "11"}
ALIASES = {
    "vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
    "explorer": "file explorer", "files": "file explorer", "cmd": "command prompt", "browser": "google chrome",
    "chrome": "google chrome", "studio": "roblox studio", "gta": "grand theft auto", "cod": "call of duty",
    "csgo": "counter strike", "cs": "counter strike", "ets2": "euro truck simulator 2", "bf3": "battlefield 3",
    "hoi4": "hearts of iron iv", "fc": "ea sports fc", "fifa": "ea sports fc", "settings": "settings",
}
# never treat these as games or apps
BAD_EXE = re.compile(
    r"unins|uninstall|setup|install|redist|vc_?redist|vcredist|dxsetup|dxwebsetup|directx|dotnet|ndp\d|crash|"
    r"report|helper|prereq|easyanticheat|eac_?setup|battleye|be_?service|update|patch|cleanup|repair|config|"
    r"settings|register|activation|quicksfv|notification|cefprocess|cef_?subprocess|webhelper|"
    r"overlay|benchmark|server|dedicated|debug|editor|modmanager|unitycrash|ue4prereq|physx|oalinst|touchup|"
    r"vulkan|elevate|sandbox|bugsplat|errorreport|socialclub|steamerrorreporter|^start$|^game$|^dxcache|whql|driver|"
    r"^pythonw?$|^python3|^pip\d*$|^node$|^npm|esbuild|^ct2-|^rar$|^uv$|^git$", re.I)
SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "users", "$recycle.bin", "recovery",
             "system volume information", "windowsapps", "wpsystem", "xboxgames", "perflogs", "msocache", "$windows.~bt",
             "$windows.~ws", "intel", "amd", "nvidia", "drivers", "temp", "tmp", "boot", "config.msi", "onedrivetemp",
             "steamapps", "steamlibrary", "steam", "epic games", "node_modules", ".git", "__pycache__", ".vscode",
             "windows iso", "oem", "logs", "cache"}
SKIP_WORDS = re.compile(r"backup|\bsaves?\b|\btemp\b|\blogs?\b|screenshots|\bmods?\b|crack$|^_", re.I)
STEAM_SKIP = re.compile(r"redistributable|steamworks|proton|steam linux runtime|steamvr|soundtrack|dedicated server|sdk$", re.I)


# ------------------------------------------------------------------ names
def norm(s: str) -> str:
    """lower case, words only, number words and roman numerals as digits"""
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[™®©:'’\.\-_,!()\[\]+]", " ", s)
    words = []
    for w in s.split():
        w = "".join(ch for ch in w if ch.isalnum())
        if not w:
            continue
        words.append(NUM_WORDS.get(w, ROMAN.get(w, w) if words else w))
    return " ".join(words)


def initials(n: str) -> str:
    """'red dead redemption 2' -> 'rdr2', 'grand theft auto 5' -> 'gta5'"""
    out = ""
    for w in n.split():
        if w.isdigit():
            out += w
        elif w not in ("of", "the", "and", "a"):
            out += w[0]
    return out


def clean_folder(name: str) -> str:
    """'Planet.Coaster.v1.13.2.69904.Incl.ALL.DLC' -> 'Planet Coaster', 'Air.Defender.Build.22806726' -> 'Air Defender'"""
    s = re.sub(r"[._]+", " ", name)
    s = re.split(r"\s(?:v\s?\d|build\s?\d|build$|incl\b|update\b|repack|multi\d|\d{5,}|goty\b|deluxe edition|"
                 r"complete edition|-[a-z0-9]+$)|-(?:[A-Za-z0-9]+)$", s, maxsplit=1, flags=re.I)[0]
    s = re.sub(r"\s(?:build|v)$", "", s.strip(), flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" -") or name


def keys(name: str, exe: str = "") -> set:
    n = norm(name)
    k = {n, n.replace(" ", ""), initials(n)}
    if exe:
        stem = norm(Path(exe).stem)
        k |= {stem, stem.replace(" ", "")}
    return {x for x in k if len(x) >= 2}


# ------------------------------------------------------------------ drives
def drives() -> list:
    """Fixed and removable drives: [{"letter": "E", "label": "CRACK GAMES", "type": "fixed", "total_gb", "free_gb"}]"""
    k32 = ctypes.windll.kernel32
    out = []
    mask = k32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        if not mask >> i & 1:
            continue
        root = f"{letter}:\\"
        kind = {2: "removable", 3: "fixed", 4: "network", 5: "cd", 6: "ram"}.get(k32.GetDriveTypeW(root), "other")
        if kind not in ("fixed", "removable", "network"):
            continue
        label = ctypes.create_unicode_buffer(261)
        if not k32.GetVolumeInformationW(root, label, 261, None, None, None, None, 0):
            continue  # empty card reader etc.
        free, total = ctypes.c_ulonglong(), ctypes.c_ulonglong()
        k32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), ctypes.byref(free))
        out.append({"letter": letter, "label": label.value, "type": kind,
                    "total_gb": round(total.value / 1e9), "free_gb": round(free.value / 1e9)})
    return out


def drive_root(hint: str):
    """'E', 'e:', 'E drive', 'crack games', 'the crack games drive' -> 'E:\\' (or None)."""
    h = norm(re.sub(r"\b(the|my|drive|disk|partition|hard|ssd|hdd|called|named)\b", " ", hint or "", flags=re.I))
    if not h:
        return None
    if re.fullmatch(r"[a-z]", h.replace(" ", "")):
        root = h.replace(" ", "").upper() + ":\\"
        return root if os.path.isdir(root) else None
    best, score = None, 0.0
    for d in drives():
        lab = norm(d["label"])
        if not lab:
            continue
        s = 1.0 if lab == h or lab.replace(" ", "") == h.replace(" ", "") else difflib.SequenceMatcher(None, h, lab).ratio()
        if h in lab or lab in h:
            s = max(s, 0.85)
        if s > score:
            best, score = d["letter"] + ":\\", s
    return best if score >= 0.6 else None


# ------------------------------------------------------------------ sources
def _start_menu() -> list:
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
            capture_output=True, timeout=40, creationflags=NO_WINDOW)
        data = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
        if isinstance(data, dict):
            data = [data]
        return [{"name": a["Name"], "kind": "start", "id": a["AppID"]} for a in data if a.get("Name") and a.get("AppID")]
    except Exception as e:
        print(f"[apps] start menu: {e}")
        return []


def _vdf_values(text: str, key: str) -> list:
    return [m.replace("\\\\", "\\") for m in re.findall(rf'"{key}"\s+"([^"]*)"', text, re.I)]


def _steam_root():
    try:
        import winreg
        for hive, sub, val in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                               (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath")):
            try:
                with winreg.OpenKey(hive, sub) as k:
                    p = winreg.QueryValueEx(k, val)[0]
                    if p and os.path.isdir(p):
                        return os.path.normpath(p)
            except OSError:
                pass
    except Exception:
        pass
    return None


def _steam() -> list:
    root = _steam_root()
    libs = set()
    if root:
        libs.add(root)
        vdf = Path(root) / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            libs |= {os.path.normpath(p) for p in _vdf_values(vdf.read_text("utf-8", "replace"), "path")}
    for d in drives():  # libraries Steam forgot about
        for p in (f"{d['letter']}:\\SteamLibrary", f"{d['letter']}:\\Steam"):
            if os.path.isdir(os.path.join(p, "steamapps")):
                libs.add(p)
    out, seen = [], set()
    for lib in libs:
        for acf in Path(lib, "steamapps").glob("appmanifest_*.acf"):
            try:
                t = acf.read_text("utf-8", "replace")
                appid = (_vdf_values(t, "appid") or [""])[0]
                name = (_vdf_values(t, "name") or [""])[0]
                folder = (_vdf_values(t, "installdir") or [""])[0]
            except OSError:
                continue
            if not appid or not name or appid in seen or STEAM_SKIP.search(name) or appid == "228980":
                continue
            seen.add(appid)
            if name.startswith("appid_") and folder:
                name = folder
            path = os.path.join(lib, "steamapps", "common", folder)
            out.append({"name": name, "kind": "steam", "id": appid, "path": path,
                        "exe": _best_exe(path, name) if os.path.isdir(path) else ""})
    return out


def _epic() -> list:
    out = []
    man = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests"
    for f in man.glob("*.item"):
        try:
            j = json.loads(f.read_text("utf-8", "replace"))
        except Exception:
            continue
        name, loc, exe = j.get("DisplayName"), j.get("InstallLocation"), j.get("LaunchExecutable")
        if not name or not loc:
            continue
        uri = f"com.epicgames.launcher://apps/{j.get('CatalogNamespace')}%3A{j.get('CatalogItemId')}%3A{j.get('AppName')}?action=launch&silent=true"
        out.append({"name": name, "kind": "epic", "id": uri, "path": loc,
                    "exe": os.path.join(loc, exe) if exe else _best_exe(loc, name)})
    return out


def _exe_score(path: str, depth: int, size: int, want: str) -> float:
    stem = norm(Path(path).stem)
    flat, w = stem.replace(" ", ""), want.replace(" ", "")
    s = difflib.SequenceMatcher(None, flat, w).ratio() * 3
    if flat and (flat == initials(want) or flat == w):
        s += 3
    elif flat and (initials(want) and initials(want) in flat or w.startswith(flat) or flat in w):
        s += 1.2
    if "shipping" in stem or "win64" in stem:
        s += 0.4
    if "launcher" in stem:
        s -= 0.6
    s += math.log10(max(size, 1)) * 0.35
    s -= depth * 0.7
    return s


def _best_exe(folder: str, name: str, max_depth: int = 3, max_files: int = 4000):
    """The .exe in `folder` most likely to be the game itself."""
    want = norm(name)
    best, best_s, seen = "", -1e9, 0
    base_depth = folder.rstrip("\\/").count(os.sep)
    for dirpath, dirnames, filenames in os.walk(folder):
        depth = dirpath.rstrip("\\/").count(os.sep) - base_depth
        if depth >= max_depth:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if not re.search(r"redist|_commonredist|directx|vcredist|support|crash|"
                                                              r"engine$|tools|prereq|installer|backup|mods?$|"
                                                              r"__|\.git|logs?$|saves?$|screenshots|node_modules|^\.?venv$|"
                                                              r"site-packages|^scripts$|^python$|^dist$|^build$", d, re.I)]
        for f in filenames:
            seen += 1
            if not f.lower().endswith(".exe") or BAD_EXE.search(f[:-4]):
                continue
            p = os.path.join(dirpath, f)
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            if size < 90_000:
                continue
            sc = _exe_score(p, depth, size, want)
            if sc > best_s:
                best, best_s = p, sc
        if seen > max_files:
            break
    return best


def _scan_drives(budget: float = 90.0) -> list:
    """Game and program folders on every drive: the top of each drive, and inside folders that hold several
    games (D:/Games, E:/Crack Games/Action, ...). The system drive's own programs come from the Start menu
    and the installed-programs list instead."""
    end = time.time() + budget
    out = []
    for d in drives():
        if d["type"] != "fixed":
            continue
        root = d["letter"] + ":\\"
        is_system = os.path.normcase(root) == os.path.normcase(os.environ.get("SystemDrive", "C:") + "\\")
        try:
            tops = [e for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for e in tops:
            if time.time() > end:
                return out
            low = e.name.lower()
            if low in SKIP_DIRS or low.startswith(("$", ".")) or SKIP_WORDS.search(e.name):
                if not (low in ("program files", "program files (x86)") and not is_system):
                    continue
            if is_system and not re.search(r"games?|jeux|spiele|crack|repack|portable", low):
                continue
            _scan_folder(out, e.path, e.name, d, 0, end)
    return out


PROJECT_MARKERS = (".git", "package.json", "pyproject.toml", "requirements.txt", ".venv", "Cargo.toml", "go.mod", ".sln")
NOT_A_GAME_DIR = re.compile(r"^(bin|binaries|engine|tools?|redist|_?commonredist|data|content|x64|x86|win64|win32|"
                            r"plugins|support|docs?|manual|extras?|dlc|mods?|saves?|logs?|cache|launcher|prereq.*|"
                            r"directx|vcredist|.+\.app)$", re.I)


def _top_exe(path: str) -> bool:
    try:
        return any(f.name.lower().endswith(".exe") and not BAD_EXE.search(f.name[:-4]) and f.is_file()
                   for f in os.scandir(path))
    except OSError:
        return False


def _scan_folder(out: list, path: str, folder: str, d: dict, depth: int, end: float):
    """One folder: a game/program, or a folder of them (then each one inside is looked at)."""
    if time.time() > end or any(os.path.exists(os.path.join(path, m)) for m in PROJECT_MARKERS):
        return
    low = folder.lower()
    container = low in ("program files", "program files (x86)") or bool(
        re.fullmatch(r"(?:my |all |pc |cracked? |installed )?(?:games?|jeux|spiele|crack(?:ed)? games|repacks?|"
                     r"portable(?: apps)?|apps|software|programs)", low))
    if not container and depth < 2 and not _top_exe(path):
        try:
            subs = [x for x in os.scandir(path) if x.is_dir(follow_symlinks=False)
                    and not NOT_A_GAME_DIR.match(x.name) and not SKIP_WORDS.search(x.name)]
        except OSError:
            subs = []
        if len(subs) >= 2:
            with_games = 0
            for x in subs[:40]:
                if _top_exe(x.path) or _best_exe(x.path, clean_folder(x.name), max_depth=2, max_files=600):
                    with_games += 1
                    if with_games >= 2:
                        container = True
                        break
    if container and depth < 3:
        try:
            subs = [x for x in os.scandir(path) if x.is_dir(follow_symlinks=False)]
        except OSError:
            return
        for x in subs:
            if not SKIP_WORDS.search(x.name) and not NOT_A_GAME_DIR.match(x.name):
                _scan_folder(out, x.path, x.name, d, depth + 1, end)
        return
    _add_folder(out, path, folder, d)


def _add_folder(out: list, path: str, folder: str, d: dict):
    name = clean_folder(folder)
    exe = _best_exe(path, name)
    if exe:
        out.append({"name": name, "kind": "exe", "exe": exe, "path": path, "drive": f"{d['letter']}: {d['label']}".strip()})


NOT_AN_APP = re.compile(r"redistributable|runtime|driver|\bsdk\b|update for|hotfix|security update|visual c\+\+|"
                        r"\.net (?:framework|desktop)|directx|vcredist|webview2|windows app runtime|microsoft edge update|"
                        r"service pack|language pack|\bkb\d{6,}|uninstall|helper|redist|prerequisites?|physx|"
                        r"vulkan|openal|bonjour|chipset|firmware|audio driver|realtek|intel\(r\)|amd software installer", re.I)


CLI_TOOLS = re.compile(r"^(python|git|node\.?js|openjdk|java|microsoft build of openjdk|deno|ffmpeg|yt-dlp|claude code|"
                       r"powershell|cmake|go programming|rust|ruby|perl|php|wsl|figma agent|tortoise)", re.I)
CLI_EXES = {"git-cmd", "git-bash", "python", "pythonw", "java", "javaw", "node", "deno", "ffmpeg", "yt-dlp", "claude",
            "jaccessinspector", "figma_agent", "pwsh", "cmake"}


def _installed_programs() -> list:
    """Everything in Settings > Apps > Installed apps (games installed by setup programs and repacks too)."""
    import winreg
    out = []
    places = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
              (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
              (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall")]
    for hive, sub in places:
        try:
            key = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        with key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    with winreg.OpenKey(key, winreg.EnumKey(key, i)) as e:
                        def val(n, default=""):
                            try:
                                return winreg.QueryValueEx(e, n)[0]
                            except OSError:
                                return default
                        name = str(val("DisplayName")).strip()
                        if (not name or val("SystemComponent", 0) == 1 or val("ParentKeyName") or
                                str(val("ReleaseType")).lower() in ("update", "hotfix", "security update") or NOT_AN_APP.search(name)):
                            continue
                        icon = str(val("DisplayIcon")).split(",")[0].strip().strip('"')
                        loc = str(val("InstallLocation")).strip().strip('"')
                except OSError:
                    continue
                exe = ""
                if icon.lower().endswith(".exe") and os.path.isfile(icon) and not BAD_EXE.search(Path(icon).stem):
                    exe = icon
                elif loc and os.path.isdir(loc) and not os.path.normcase(loc).startswith(os.path.normcase(os.environ.get("WINDIR", r"C:\Windows"))):
                    exe = _best_exe(loc, name, max_depth=2, max_files=1500)
                low = exe.lower().replace("\\", "/")
                if exe and (any(x in low for x in ("/winget/packages/", "/package cache/", "/jdk", "/nodejs/"))
                            or CLI_TOOLS.search(name) or Path(exe).stem.lower() in CLI_EXES):
                    continue
                if exe:
                    name = re.sub(r"\s+for\s+" + re.escape(os.environ.get("USERNAME", "~")) + r"$", "", name, flags=re.I)
                    clean = re.sub(r"\s*(?:\(x64\)|\(x86\)|\(64-bit\)|\(32-bit\)|version\s[\d.]+|v?\d+(?:\.\d+){1,3}\w*)\s*$", "", name, flags=re.I).strip()
                    out.append({"name": clean or name, "kind": "exe", "exe": exe, "path": os.path.dirname(exe)})
    return out


def _desktop_shortcuts() -> list:
    """Shortcuts on the desktop (yours and the shared one): games often only have one of these."""
    out = []
    dirs = [Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop",
            Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop"]
    for d in dirs:
        try:
            for f in d.iterdir():
                if f.suffix.lower() in (".lnk", ".url") and not BAD_EXE.search(f.stem):
                    out.append({"name": re.sub(r"\s*-\s*shortcut$", "", f.stem, flags=re.I), "kind": "shortcut", "exe": str(f), "path": str(d)})
        except OSError:
            pass
    return out


def _load_learned() -> list:
    try:
        data = json.loads(INDEX_PATH.read_text("utf-8"))
        return [a for a in data.get("apps", []) if a.get("kind") == "learned" and os.path.exists(a.get("exe", ""))]
    except Exception:
        return []


# ------------------------------------------------------------------ the index
def rebuild() -> list:
    """Scans everything (takes a few seconds to a minute). Safe to call from any thread."""
    with _lock:
        if _state["scanning"]:
            return _state["apps"]
        _state["scanning"] = True
    try:
        t0 = time.time()
        apps = _load_learned()
        for src in (_steam, _epic, _desktop_shortcuts, _scan_drives, _start_menu, _installed_programs):
            try:
                apps += src()
            except Exception as e:
                print(f"[apps] {src.__name__}: {e}")
        merged, seen = [], set()
        for a in apps:  # first source wins: learned > steam > epic > drive scan > start menu
            n = norm(a["name"])
            dup = n in seen or (a["kind"] in ("exe", "start") and a.get("exe") and
                                any(m.get("exe") and os.path.normcase(m["exe"]) == os.path.normcase(a["exe"]) for m in merged))
            if not n or dup:
                continue
            seen.add(n)
            merged.append(a)
        with _lock:
            _state.update(t=time.time(), apps=merged, loaded=True)
        try:
            INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = INDEX_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps({"t": time.time(), "apps": merged}, ensure_ascii=False), "utf-8")
            tmp.replace(INDEX_PATH)
        except OSError:
            pass
        print(f"[apps] indexed {len(merged)} apps and games in {time.time() - t0:.1f}s")
        return merged
    finally:
        _state["scanning"] = False


def all_apps() -> list:
    if not _state["loaded"]:
        try:
            data = json.loads(INDEX_PATH.read_text("utf-8"))
            with _lock:
                _state.update(t=data.get("t", 0), apps=data.get("apps", []), loaded=True)
        except Exception:
            rebuild()
    return _state["apps"]


def refresh_in_background(max_age: float = 6 * 3600):
    if time.time() - _state["t"] > max_age and not _state["scanning"]:
        threading.Thread(target=rebuild, daemon=True).start()


def _query(q: str) -> str:
    q = re.sub(r"\b(the game|game|the app|app|program|application|on (?:my )?pc|for me)\b", " ", q.lower())
    q = re.sub(r"\b([a-z])\s(?=[a-z0-9]\b)", r"\1", q)  # "r d r 2" -> "rdr2"
    n = norm(q)
    return norm(ALIASES.get(n, ALIASES.get(n.replace(" ", ""), n)))


def score(q: str, a: dict) -> float:
    n = norm(a["name"])
    flat_q = q.replace(" ", "")
    ks = keys(a["name"], a.get("exe", "") if a["kind"] != "start" else "")
    if q == n or flat_q in ks:
        return 1.0
    qw, nw = q.split(), n.split()
    s = difflib.SequenceMatcher(None, q, n).ratio()
    if qw and all(any(w == x or (len(w) >= 3 and x.startswith(w)) for x in nw) for w in qw):
        s = max(s, 0.9 - 0.015 * max(0, len(nw) - len(qw)))
    elif n.startswith(q) or q in nw:
        s = max(s, 0.85)
    elif len(q) >= 4 and q in n:
        s = max(s, 0.75)
    ini = initials(n)
    if len(flat_q) >= 3 and ini and (ini.startswith(flat_q) or flat_q.startswith(ini) and len(ini) >= 3):
        s = max(s, 0.8)
    return s


def find(name: str, drive: str = "", n: int = 1, min_score: float = 0.62):
    """Best matches for a spoken name: one dict (n=1) or a list of (score, app). Optionally only on one drive."""
    q = _query(name)
    if not q:
        return None if n == 1 else []
    root = drive_root(drive) if drive else None
    ranked = []
    for a in all_apps():
        if root and not (a.get("exe") or a.get("path") or "").upper().startswith(root.upper()):
            continue
        s = score(q, a)
        if a["kind"] in GAME_KINDS:
            s += 0.02  # a game beats a same-named Start menu shortcut to its launcher
        ranked.append((s, a))
    ranked.sort(key=lambda x: x[0], reverse=True)
    if n == 1:
        return ranked[0][1] if ranked and ranked[0][0] >= min_score else None
    return [(round(s, 2), a) for s, a in ranked[:n]]


def find_or_rescan(name: str, drive: str = ""):
    a = find(name, drive)
    if a is None and time.time() - _state["t"] > 30:
        rebuild()
        a = find(name, drive)
    return a


GAME_KINDS = ("steam", "epic", "exe", "learned", "shortcut")


def launch(a: dict) -> None:
    if a["kind"] == "shortcut":
        os.startfile(a["exe"])
    elif a["kind"] == "start":
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{a['id']}"])
    elif a["kind"] == "steam":
        os.startfile(f"steam://rungameid/{a['id']}")
    elif a["kind"] == "epic":
        os.startfile(a["id"])
    else:
        launch_path(a["exe"])


ALLOWED_RUN = {".exe", ".lnk", ".url", ".appref-ms"}


def launch_path(path: str) -> str:
    """Starts a program (.exe/.lnk/.url) from its own folder, the way double-clicking it does."""
    real = os.path.realpath(path.strip().strip('"'))
    if not os.path.isfile(real):
        raise ValueError(f"{path} doesn't exist")
    ext = os.path.splitext(real)[1].lower()
    if ext not in ALLOWED_RUN:
        raise ValueError("I only start programs (.exe) and shortcuts (.lnk/.url), not scripts or other files")
    low = real.lower()
    windir = os.environ.get("WINDIR", r"C:\Windows").lower()
    if low.startswith(windir + "\\") and not low.endswith(("notepad.exe", "calc.exe", "mspaint.exe", "taskmgr.exe", "explorer.exe")):
        raise ValueError("I don't run Windows system programs directly")
    temp = os.environ.get("TEMP", "").lower()
    downloads = str(Path.home() / "Downloads").lower()
    if (temp and low.startswith(temp)) or low.startswith(downloads + "\\"):
        raise ValueError("For safety I don't run freshly downloaded or temporary programs; open that one yourself")
    os.startfile(real, cwd=os.path.dirname(real))
    return real


def learn(path: str, name: str = "") -> dict:
    """Remembers a program Nova found by searching, so next time "open <name>" is instant."""
    p = Path(path)
    nm = name.strip() or clean_folder(p.parent.name)
    a = {"name": nm, "kind": "learned", "exe": str(p), "path": str(p.parent)}
    with _lock:
        apps = [x for x in _state["apps"] if norm(x["name"]) != norm(nm)]
        _state["apps"] = [a] + apps
    try:
        tmp = INDEX_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"t": _state["t"], "apps": _state["apps"]}, ensure_ascii=False), "utf-8")
        tmp.replace(INDEX_PATH)
    except OSError:
        pass
    return a


# ------------------------------------------------------------------ drive search
SEARCH_SKIP = {"windows", "$recycle.bin", "system volume information", "windowsapps", "wpsystem", "node_modules",
               ".git", "__pycache__", "winsxs", "recovery", "config.msi", "$windows.~bt"}


def process_names(a: dict) -> list:
    """The .exe names an app or game runs as, for closing it ("close rdr2")."""
    names = set()
    if a.get("exe", "").lower().endswith(".exe"):
        names.add(os.path.basename(a["exe"]).lower())
    folder = a.get("path") or ""
    if a["kind"] in ("steam", "epic", "exe", "learned") and os.path.isdir(folder):
        for dirpath, dirnames, filenames in os.walk(folder):
            if dirpath.count(os.sep) - folder.count(os.sep) > 3:
                dirnames[:] = []
            names |= {f.lower() for f in filenames if f.lower().endswith(".exe") and not BAD_EXE.search(f[:-4])}
            if len(names) > 30:
                break
    return sorted(names)


def search(query: str, root: str = "", kind: str = "any", limit: int = 25, budget: float = 15.0) -> dict:
    """Files and folders whose name contains every word of `query` (or its initials), on one drive/folder or
    every drive. kind: any | folder | program. Searches shallow folders on every drive first, so game and
    program folders turn up in a second or two."""
    from collections import deque
    words = norm(query).split()
    if not words:
        return {"results": [], "searched": [], "complete": True}
    flat = "".join(words)
    if root:
        roots = [os.path.normpath(root) + ("\\" if len(os.path.normpath(root)) == 2 else "")]
    else:
        system = os.environ.get("SystemDrive", "C:").upper()[0]
        ds = [d for d in drives() if d["type"] in ("fixed", "removable")]
        roots = [d["letter"] + ":\\" for d in sorted(ds, key=lambda d: d["letter"] == system)]
    end = time.time() + budget
    hits, complete = [], True

    def match(name: str) -> bool:
        n = norm(clean_folder(name) if "." in name else name)
        return all(w in n for w in words) or flat in n.replace(" ", "") or (len(flat) >= 3 and initials(n) == flat)

    queue = deque((r, 0) for r in roots)
    first_hit = None
    while queue:
        if time.time() > end or len(hits) >= limit * 4:
            complete = False
            break
        path, depth = queue.popleft()
        if first_hit is not None and depth > first_hit + 2:
            complete = False  # good matches near the top already; deeper ones are rarely what's wanted
            break
        try:
            entries = list(os.scandir(path))
        except OSError:
            continue
        for e in entries:
            name = e.name
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                low = name.lower()
                if low in SEARCH_SKIP or name.startswith("$") or (depth == 0 and low == "windows"):
                    continue
                if kind in ("any", "folder", "program") and match(name):
                    hits.append({"path": e.path, "type": "folder"})
                    first_hit = depth if first_hit is None else first_hit
                if depth < 12:
                    queue.append((e.path, depth + 1))
            elif kind != "folder":
                is_prog = name.lower().endswith((".exe", ".lnk", ".url"))
                if kind == "program" and not is_prog:
                    continue
                if match(os.path.splitext(name)[0]):
                    hits.append({"path": e.path, "type": "program" if is_prog else "file"})
                    first_hit = depth if first_hit is None else first_hit
    order = {"folder": 0, "program": 1, "file": 2}
    hits.sort(key=lambda h: (order[h["type"]], h["path"].count(os.sep)))
    out = hits[:limit]
    for h in out[:6]:  # a found game folder: say which exe would start it
        if h["type"] == "folder":
            exe = _best_exe(h["path"], clean_folder(os.path.basename(h["path"])), max_files=1500)
            if exe:
                h["game_exe"] = exe
    return {"results": out, "searched": roots, "complete": complete}
