"""Controls this Windows PC: mouse, keyboard, media, power, screen, processes."""
import ctypes
import io
import os
import subprocess
import time
import webbrowser
from ctypes import wintypes
from xml.sax.saxutils import escape

import psutil
from PIL import ImageGrab

user32 = ctypes.WinDLL("user32", use_last_error=True)
NO_WINDOW = 0x08000000

# ---------------------------------------------------------------- SendInput
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    i = INPUT(type=0)
    i.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C,
            0xA3, 0xA5, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}


def _key(vk: int = 0, up: bool = False, scan: int = 0, unicode: bool = False) -> INPUT:
    flags = (2 if up else 0) | (4 if unicode else 0) | (1 if vk in EXTENDED else 0)
    i = INPUT(type=1)
    i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


# ------------------------------------------------------------------ mouse
def mouse_move(dx: float, dy: float) -> None:
    _send(_mouse(0x0001, int(round(dx)), int(round(dy))))


BUTTONS = {"left": (0x02, 0x04), "right": (0x08, 0x10), "middle": (0x20, 0x40)}


def mouse_click(button: str = "left", double: bool = False) -> None:
    down, up = BUTTONS.get(button, BUTTONS["left"])
    for _ in range(2 if double else 1):
        _send(_mouse(down), _mouse(up))


def mouse_button(button: str, pressed: bool) -> None:
    down, up = BUTTONS.get(button, BUTTONS["left"])
    _send(_mouse(down if pressed else up))


def mouse_scroll(dy: float, dx: float = 0) -> None:
    if dy:
        _send(_mouse(0x0800, data=int(-dy)))
    if dx:
        _send(_mouse(0x1000, data=int(dx)))


# --------------------------------------------------------------- keyboard
VK = {
    "enter": 0x0D, "backspace": 0x08, "tab": 0x09, "esc": 0x1B, "space": 0x20,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "win": 0x5B,
    "ctrl": 0x11, "alt": 0x12, "shift": 0x10, "printscreen": 0x2C, "capslock": 0x14,
    "volup": 0xAF, "voldown": 0xAE, "mute": 0xAD,
    "playpause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2,
}
VK.update({f"f{n}": 0x6F + n for n in range(1, 13)})


def _vk(name: str) -> int:
    name = name.lower()
    if name in VK:
        return VK[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"unknown key: {name}")


def press(combo: str, repeat: int = 1) -> None:
    """Press a key or combo like "enter", "ctrl+c", "alt+tab", "win+d", "ctrl+shift+esc"."""
    keys = [_vk(k) for k in combo.split("+") if k]
    for _ in range(max(1, min(repeat, 50))):
        _send(*[_key(k) for k in keys], *[_key(k, up=True) for k in reversed(keys)])


def type_text(text: str) -> None:
    for ch in text:
        if ch == "\n":
            press("enter")
            continue
        units = ch.encode("utf-16-le")
        for j in range(0, len(units), 2):
            code = int.from_bytes(units[j:j + 2], "little")
            _send(_key(scan=code, unicode=True), _key(scan=code, unicode=True, up=True))


# ------------------------------------------------------------------ power
def power(action: str) -> None:
    if action == "lock":
        user32.LockWorkStation()
    elif action == "screen_off":
        user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)  # HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER
    elif action == "sleep":
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], creationflags=NO_WINDOW)
    elif action == "shutdown":
        subprocess.Popen(["shutdown", "/s", "/t", "30", "/c", "Tether: shutting down in 30 s"], creationflags=NO_WINDOW)
    elif action == "restart":
        subprocess.Popen(["shutdown", "/r", "/t", "30", "/c", "Tether: restarting in 30 s"], creationflags=NO_WINDOW)
    elif action == "cancel":
        subprocess.Popen(["shutdown", "/a"], creationflags=NO_WINDOW)
    else:
        raise ValueError(f"unknown power action: {action}")


# ----------------------------------------------------------------- screen
def screenshot_jpeg(max_width: int = 1600, quality: int = 70) -> bytes:
    img = ImageGrab.grab(all_screens=True)
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


# ------------------------------------------------------------------ stats
_boot = psutil.boot_time()


def stats() -> dict:
    vm = psutil.virtual_memory()
    try:
        disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
        disk_pct = disk.percent
        disk_free = disk.free
    except Exception:
        disk_pct, disk_free = None, None
    bat = psutil.sensors_battery()
    return {
        "cpu": psutil.cpu_percent(interval=None),
        "ram": vm.percent,
        "ram_used": vm.used,
        "ram_total": vm.total,
        "disk": disk_pct,
        "disk_free": disk_free,
        "battery": None if bat is None else {"percent": bat.percent, "plugged": bat.power_plugged},
        "uptime": int(time.time() - _boot),
        "host": os.environ.get("COMPUTERNAME", ""),
    }


def processes(limit: int = 30) -> list:
    """Running apps grouped by name, biggest memory first."""
    groups: dict = {}
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            name = p.info["name"] or "?"
            mem = p.info["memory_info"].rss if p.info["memory_info"] else 0
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        g = groups.setdefault(name, {"name": name, "mem": 0, "count": 0})
        g["mem"] += mem
        g["count"] += 1
    return sorted(groups.values(), key=lambda g: g["mem"], reverse=True)[:limit]


PROTECTED = {"system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
             "services.exe", "lsass.exe", "svchost.exe", "explorer.exe", "dwm.exe", "python.exe",
             "pythonw.exe"}


def kill(name: str) -> int:
    if name.lower() in PROTECTED:
        raise ValueError(f"{name} is protected")
    n = 0
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() == name.lower():
            try:
                p.terminate()
                n += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    return n


def set_volume(level: int) -> int:
    """Sets the volume to about `level`% using the volume keys (each press is 2%)."""
    level = max(0, min(100, int(level)))
    press("voldown", 50)
    if level:
        press("volup", round(level / 2))
    return level


# ------------------------------------------------------------------- apps
_apps_cache = {"t": 0.0, "apps": []}


def installed_apps(max_age: float = 600) -> list:
    """Every app in the Start menu, including Store apps: [{"name", "id"}]."""
    if time.time() - _apps_cache["t"] < max_age and _apps_cache["apps"]:
        return _apps_cache["apps"]
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
            capture_output=True, timeout=30, creationflags=NO_WINDOW)
        import json
        data = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
        if isinstance(data, dict):
            data = [data]
        apps = [{"name": a["Name"], "id": a["AppID"]} for a in data if a.get("Name") and a.get("AppID")]
        _apps_cache.update(t=time.time(), apps=apps)
    except Exception as e:
        print(f"[apps] {e}")
    return _apps_cache["apps"]


def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum() or ch == " ").strip()


def find_app(name: str):
    """Best Start-menu match for a spoken app name, or None."""
    import difflib
    aliases = {"vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
               "explorer": "file explorer", "files": "file explorer", "terminal": "terminal", "cmd": "command prompt",
               "word": "word", "excel": "excel", "browser": "google chrome", "studio": "roblox studio"}
    q = _norm(aliases.get(_norm(name), name))
    if not q:
        return None
    best, score = None, 0.0
    for a in installed_apps():
        n = _norm(a["name"])
        if n == q:
            return a
        s = difflib.SequenceMatcher(None, q, n).ratio()
        if n.startswith(q) or q in n.split():
            s = max(s, 0.9 - 0.01 * max(0, len(n) - len(q)) / 4)
        elif q in n:
            s = max(s, 0.75)
        if s > score:
            best, score = a, s
    return best if score >= 0.62 else None


def launch_app(app: dict) -> None:
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app['id']}"])


def close_app(name: str) -> list:
    """Ends processes whose name matches (e.g. "spotify" -> Spotify.exe). Returns the names ended."""
    q = _norm(name).replace(" ", "")
    ended = set()
    for p in psutil.process_iter(["name"]):
        pname = (p.info["name"] or "")
        base = _norm(pname.rsplit(".", 1)[0]).replace(" ", "")
        if q and (base == q or (len(q) >= 4 and base.startswith(q))) and pname.lower() not in PROTECTED:
            try:
                p.terminate()
                ended.add(pname)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    return sorted(ended)


# ------------------------------------------------------------------- misc
def open_url(url: str) -> None:
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("only http(s) links")
    webbrowser.open(url)


def run_quick_action(command: str) -> None:
    subprocess.Popen(os.path.expandvars(command), shell=True, creationflags=NO_WINDOW)


def open_folder(path: str) -> None:
    subprocess.Popen(["explorer", path])


_PS_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text>{title}</text><text>{body}</text></binding></visual></toast>')
$app = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def toast(title: str, body: str) -> None:
    """Small Windows notification. Best effort: failures are ignored."""
    def clean(s: str) -> str:
        return escape(s[:200]).replace("'", "&apos;")
    script = _PS_TOAST.replace("{title}", clean(title)).replace("{body}", clean(body)).replace("{{", "{").replace("}}", "}")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


# ------------------------------------------------------------ awareness
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def active_window() -> dict:
    """The window the user is looking at: {"title", "app"} (empty strings if unknown)."""
    try:
        hwnd = user32.GetForegroundWindow()
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app = psutil.Process(pid.value).name().rsplit(".", 1)[0] if pid.value else ""
        return {"title": buf.value[:200], "app": app}
    except Exception:
        return {"title": "", "app": ""}


# ------------------------------------------------------------ files
BLOCKED_EXT = {".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi",
               ".msp", ".scr", ".pif", ".lnk", ".reg", ".hta", ".cpl", ".jar", ".url", ".appref-ms"}
SKIP_DIRS = {"node_modules", ".git", "__pycache__", "appdata", "$recycle.bin", ".venv", "venv", ".cache", "library"}


def search_roots(extra=()) -> list:
    home = os.path.expanduser("~")
    roots = [os.path.join(home, d) for d in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive")]
    return [r for r in list(roots) + list(extra) if os.path.isdir(r)]


def find_files(query: str, roots: list, limit: int = 15, budget: float = 4.0) -> list:
    """Files whose name contains every word of `query`, newest first. Stops after `budget` seconds."""
    words = [w for w in query.lower().split() if w]
    if not words:
        return []
    end = time.time() + budget
    found = []
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for f in filenames:
                low = f.lower()
                if all(w in low for w in words):
                    p = os.path.join(dirpath, f)
                    try:
                        found.append({"path": p, "modified": os.path.getmtime(p), "size": os.path.getsize(p)})
                    except OSError:
                        pass
            if time.time() > end:
                break
        if time.time() > end:
            break
    found.sort(key=lambda x: x["modified"], reverse=True)
    return found[:limit]


def open_file(path: str, roots: list) -> None:
    """Opens a document/photo/video/folder with its default app. Programs and scripts are refused."""
    real = os.path.realpath(path)
    if not any(os.path.commonpath([real, os.path.realpath(r)]) == os.path.realpath(r) for r in roots):
        raise ValueError("I can only open things in your personal folders and Claude projects")
    if os.path.isfile(real) and os.path.splitext(real)[1].lower() in BLOCKED_EXT:
        raise ValueError("I don't open programs or scripts")
    if not os.path.exists(real):
        raise ValueError("that file doesn't exist")
    os.startfile(real)


# ------------------------------------------------------------ windows
def focus_window(title: str) -> bool:
    """Brings the first visible window whose title starts with `title` to the front."""
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.startswith(title):
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(cb, 0)
    if not found:
        return False
    hwnd = found[0]
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows only lets the app that last had input steal focus; a tap of Alt counts as input.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)
    return True


def open_app_window(url: str) -> None:
    """Opens `url` in a small chromeless window (Edge or Chrome app mode), else the normal browser."""
    pf = [os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "")]
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for base in pf:
            exe = os.path.join(base, rel)
            if base and os.path.isfile(exe):
                subprocess.Popen([exe, f"--app={url}", "--window-size=420,640"])
                return
    webbrowser.open(url)


# ------------------------------------------------------------ global hotkey
MODS = {"alt": 1, "ctrl": 2, "control": 2, "shift": 4, "win": 8}


def parse_hotkey(combo: str):
    """'ctrl+alt+n' -> (modifiers, vk). Raises ValueError if it isn't a valid shortcut."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError("use a combination like ctrl+alt+n")
    mods = 0
    for p in parts[:-1]:
        if p not in MODS:
            raise ValueError(f"unknown modifier {p}")
        mods |= MODS[p]
    return mods, _vk(parts[-1])


def hotkey_loop(combo: str, on_press, stop_flag: dict) -> None:
    """Runs in its own thread: calls on_press() each time the shortcut is pressed anywhere in Windows."""
    mods, vk = parse_hotkey(combo)
    if not user32.RegisterHotKey(None, 1, mods | 0x4000, vk):  # 0x4000 = MOD_NOREPEAT
        stop_flag["error"] = f"{combo} is already used by another app"
        return
    stop_flag["thread_id"] = ctypes.windll.kernel32.GetCurrentThreadId()
    stop_flag["ok"] = True
    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                on_press()
    finally:
        user32.UnregisterHotKey(None, 1)
        stop_flag["ok"] = False


def stop_hotkey(stop_flag: dict) -> None:
    tid = stop_flag.get("thread_id")
    if tid:
        user32.PostThreadMessageW(tid, 0x0012, 0, 0)  # WM_QUIT


def top_cpu() -> str:
    """Name of the app using the most CPU right now (samples for half a second)."""
    procs = list(psutil.process_iter(["name"]))
    for p in procs:
        try:
            p.cpu_percent(None)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    time.sleep(0.5)
    best, name = 0.0, ""
    for p in procs:
        try:
            c = p.cpu_percent(None)
            if c > best and p.info["name"] not in ("System Idle Process", "Idle"):
                best, name = c, (p.info["name"] or "").rsplit(".", 1)[0]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return name
