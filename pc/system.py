"""More of the PC under control: exact volume, speaker and mic mute, brightness, dark mode,
the open windows, Windows Settings pages and network details. Windows only, no extra packages."""
import ctypes
import os
import re
import socket
import subprocess
import winreg
from ctypes import wintypes

import psutil

NO_WINDOW = 0x08000000
user32 = ctypes.WinDLL("user32", use_last_error=True)
ole32 = ctypes.OleDLL("ole32")
dwmapi = ctypes.WinDLL("dwmapi")


# ------------------------------------------------------------ audio (Core Audio over raw COM)
class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    def __init__(self, s: str):
        super().__init__()
        ole32.CLSIDFromString(ctypes.c_wchar_p("{" + s + "}"), ctypes.byref(self))


CLSID_ENUM = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_ENUM = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_VOLUME = "5CDF2C82-841E-4546-9722-0CF74078229A"
SPEAKERS, MIC = 0, 1  # eRender, eCapture


def _method(ptr, index: int, *argtypes):
    """Method `index` of the COM object `ptr` (vtable order), callable with the given argument types."""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(vtbl[index])


def _release(ptr) -> None:
    if ptr:
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(ptr)


class _Endpoint:
    """IAudioEndpointVolume of the default speakers (SPEAKERS) or microphone (MIC)."""

    def __init__(self, flow: int):
        self.vol = None
        try:
            ole32.CoInitializeEx(None, 0)  # multithreaded; fine if this thread already said so
        except OSError:
            pass  # already initialised another way: COM still works here
        en, dev, vol = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        ole32.CoCreateInstance(ctypes.byref(GUID(CLSID_ENUM)), None, 23, ctypes.byref(GUID(IID_ENUM)), ctypes.byref(en))
        try:
            _method(en, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(en, flow, 0, ctypes.byref(dev))
            _method(dev, 3, ctypes.POINTER(GUID), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                dev, ctypes.byref(GUID(IID_VOLUME)), 23, None, ctypes.byref(vol))
            self.vol = vol
        finally:
            _release(dev)
            _release(en)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        _release(self.vol)

    def level(self) -> int:
        f = ctypes.c_float()
        _method(self.vol, 9, ctypes.POINTER(ctypes.c_float))(self.vol, ctypes.byref(f))
        return round(f.value * 100)

    def set_level(self, pct: int) -> None:
        _method(self.vol, 7, ctypes.c_float, ctypes.c_void_p)(self.vol, max(0, min(100, pct)) / 100, None)

    def muted(self) -> bool:
        b = wintypes.BOOL()
        _method(self.vol, 15, ctypes.POINTER(wintypes.BOOL))(self.vol, ctypes.byref(b))
        return bool(b.value)

    def set_muted(self, on: bool) -> None:
        _method(self.vol, 14, wintypes.BOOL, ctypes.c_void_p)(self.vol, bool(on), None)


def volume() -> dict:
    """{"level": 0-100, "muted": bool} of the speakers, or {} if there are none."""
    try:
        with _Endpoint(SPEAKERS) as e:
            return {"level": e.level(), "muted": e.muted()}
    except OSError:
        return {}


def set_volume(level: int) -> int:
    level = max(0, min(100, int(level)))
    with _Endpoint(SPEAKERS) as e:
        e.set_level(level)
        if level and e.muted():
            e.set_muted(False)
    return level


def change_volume(step: int) -> int:
    with _Endpoint(SPEAKERS) as e:
        level = max(0, min(100, e.level() + int(step)))
        e.set_level(level)
        if step > 0 and e.muted():
            e.set_muted(False)
    return level


def set_speaker_mute(on=None) -> bool:
    """Mutes (True), unmutes (False) or flips (None) the speakers; returns the new state."""
    with _Endpoint(SPEAKERS) as e:
        on = (not e.muted()) if on is None else bool(on)
        e.set_muted(on)
        return on


def mic_muted():
    try:
        with _Endpoint(MIC) as e:
            return e.muted()
    except OSError:
        return None  # no microphone


def set_mic_mute(on=None) -> bool:
    """Mutes (True), unmutes (False) or flips (None) the default microphone; returns the new state."""
    with _Endpoint(MIC) as e:
        on = (not e.muted()) if on is None else bool(on)
        e.set_muted(on)
        return on


# ------------------------------------------------------------ brightness (laptop and built-in screens)
def _ps(script: str, timeout: float = 8) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                       text=True, timeout=timeout, creationflags=NO_WINDOW)
    return r.stdout.strip()


def brightness():
    """Screen brightness 0-100, or None when the screen can't be dimmed from Windows (most desktop monitors)."""
    try:
        out = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop | Select-Object -First 1).CurrentBrightness")
        return int(out) if out.isdigit() else None
    except Exception:
        return None


def set_brightness(level: int) -> int:
    level = max(0, min(100, int(level)))
    out = _ps("$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop; "
              f"$m | ForEach-Object {{ Invoke-CimMethod -InputObject $_ -MethodName WmiSetBrightness -Arguments @{{Timeout=0; Brightness=[byte]{level}}} | Out-Null }}; 'ok'")
    if out != "ok":
        raise RuntimeError("this screen's brightness can't be changed from Windows (use the monitor's buttons)")
    return level


# ------------------------------------------------------------ dark mode
_THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def dark_mode() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY) as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def set_dark_mode(on: bool) -> bool:
    light = 0 if on else 1
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, light)
        winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, light)
    # tell open apps and the taskbar so they switch now
    res = ctypes.c_size_t()
    user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, ctypes.c_wchar_p("ImmersiveColorSet"), 0x0002, 1000, ctypes.byref(res))
    return bool(on)


# ------------------------------------------------------------ windows
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsZoomed.argtypes = [wintypes.HWND]
user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.IsWindow.argtypes = [wintypes.HWND]
SKIP_APPS = {"textinputhost", "applicationframehost", "shellexperiencehost", "searchhost", "startmenuexperiencehost",
             "lockapp", "systemsettingsbroker"}


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _cloaked(hwnd) -> bool:
    v = ctypes.c_int()
    dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(v), ctypes.sizeof(v))  # DWMWA_CLOAKED
    return bool(v.value)


def windows() -> list:
    """The app windows on the taskbar: [{"id", "title", "app", "minimized", "maximized", "active"}], front first."""
    out, fg = [], user32.GetForegroundWindow()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # GW_OWNER: dialogs and popups
                return True
            if user32.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
                return True
            title = _title(hwnd)
            if not title or _cloaked(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                app = psutil.Process(pid.value).name().rsplit(".", 1)[0]
            except (psutil.Error, ValueError):
                app = ""
            if app.lower() in SKIP_APPS or (app.lower() == "explorer" and title == "Program Manager"):
                return True
            out.append({"id": int(hwnd), "title": title[:160], "app": app, "minimized": bool(user32.IsIconic(hwnd)),
                        "maximized": bool(user32.IsZoomed(hwnd)), "active": hwnd == fg})
        except Exception:
            pass
        return True

    user32.EnumWindows(cb, 0)
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def find_window(name: str):
    """The window whose app or title best matches `name` (e.g. 'chrome', 'discord', 'notepad')."""
    q = _norm(name)
    if not q:
        return None
    wins = windows()
    for test in (lambda w: _norm(w["app"]) == q, lambda w: _norm(w["app"]).startswith(q),
                 lambda w: q in _norm(w["title"]), lambda w: q in _norm(w["app"]),
                 lambda w: all(t in _norm(w["title"] + " " + w["app"]) for t in q.split())):
        for w in wins:
            if test(w):
                return w
    return None


def _bring_front(hwnd) -> None:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.keybd_event(0x12, 0, 0, 0)  # an Alt tap lets us take the focus
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)


ACTIONS = ("focus", "minimize", "maximize", "restore", "close", "snap_left", "snap_right")


def window_action(target, action: str) -> dict:
    """Does `action` to a window given by id (from windows()) or by app/title name. Returns the window."""
    if action not in ACTIONS:
        raise ValueError(f"unknown window action: {action}")
    if isinstance(target, int) or (isinstance(target, str) and target.isdigit()):
        hwnd = int(target)
        if not user32.IsWindow(hwnd):
            raise LookupError("that window is gone")
        w = next((x for x in windows() if x["id"] == hwnd), {"id": hwnd, "title": _title(hwnd), "app": ""})
    else:
        w = find_window(str(target))
        if not w:
            raise LookupError(f"no open window matches '{target}'")
        hwnd = w["id"]
    if action == "focus":
        _bring_front(hwnd)
    elif action == "minimize":
        user32.ShowWindow(hwnd, 6)
    elif action == "maximize":
        _bring_front(hwnd)
        user32.ShowWindow(hwnd, 3)
    elif action == "restore":
        user32.ShowWindow(hwnd, 9)
    elif action == "close":
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: the app may still ask to save
    else:
        import control
        _bring_front(hwnd)
        if user32.IsZoomed(hwnd):
            user32.ShowWindow(hwnd, 9)
        control.press("win+left" if action == "snap_left" else "win+right")
    return w


def show_desktop() -> None:
    import control
    control.press("win+d")


def minimize_all() -> int:
    n = 0
    for w in windows():
        if not w["minimized"]:
            user32.ShowWindow(w["id"], 6)
            n += 1
    return n


# ------------------------------------------------------------ Windows Settings pages
SETTINGS = {
    "display": "display", "screen": "display", "night light": "nightlight", "sound": "sound", "audio": "sound",
    "bluetooth": "bluetooth", "devices": "bluetooth", "wifi": "network-wifi", "wi-fi": "network-wifi",
    "network": "network", "internet": "network", "vpn": "network-vpn", "hotspot": "network-mobilehotspot",
    "notifications": "notifications", "focus": "focus", "do not disturb": "notifications", "power": "powersleep",
    "battery": "batterysaver", "storage": "storagesense", "apps": "appsfeatures", "installed apps": "appsfeatures",
    "default apps": "defaultapps", "startup apps": "startupapps", "startup": "startupapps",
    "update": "windowsupdate", "windows update": "windowsupdate", "personalization": "personalization",
    "background": "personalization-background", "wallpaper": "personalization-background",
    "colors": "personalization-colors", "themes": "themes", "lock screen": "lockscreen", "taskbar": "taskbar",
    "mouse": "mousetouchpad", "touchpad": "devices-touchpad", "keyboard": "typing", "typing": "typing",
    "printers": "printers", "camera": "camera", "microphone": "privacy-microphone", "privacy": "privacy",
    "time": "dateandtime", "date": "dateandtime", "language": "regionlanguage", "accounts": "yourinfo",
    "about": "about", "multitasking": "multitasking", "gaming": "gaming-gamebar", "game mode": "gaming-gamemode",
    "graphics": "display-advancedgraphics", "clipboard": "clipboard", "accessibility": "easeofaccess",
}


def settings_page(page: str) -> str:
    """The ms-settings page for a plain name ('bluetooth', 'wifi', 'night light'), or '' if unknown."""
    q = re.sub(r"[^a-z0-9 -]+", " ", page.lower()).replace("settings", "").strip()
    q = re.sub(r"^(?:the|my|windows)\s+", "", q)
    return SETTINGS.get(q) or next((v for k, v in SETTINGS.items() if q and (k in q.split() or k == q or (len(q) > 3 and q in k))), "")


def open_settings(page: str = "") -> str:
    """Opens a Windows Settings page by a plain name ('bluetooth', 'display'...). Returns the page opened."""
    uri = settings_page(page) if page else ""
    os.startfile("ms-settings:" + uri)
    return uri or "home"


# ------------------------------------------------------------ network
def network() -> dict:
    """Local IP, Wi-Fi name and signal, and whether the PC is online. Nothing leaves the PC."""
    info = {"ip": "", "wifi": "", "signal": "", "online": False, "adapters": []}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # a reserved test address: picks the outgoing interface, sends nothing
            info["ip"] = s.getsockname()[0]
    except OSError:
        pass
    stats = psutil.net_if_stats()
    for name, addrs in psutil.net_if_addrs().items():
        st = stats.get(name)
        if not st or not st.isup or name.lower().startswith(("loopback", "vethernet", "vmware", "virtualbox")):
            continue
        ips = [a.address for a in addrs if a.family == socket.AF_INET and not a.address.startswith("169.254")]
        if ips:
            info["adapters"].append({"name": name, "ip": ips[0]})
    try:
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=5,
                             creationflags=NO_WINDOW).stdout
        m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
        sig = re.search(r"^\s*Signal\s*:\s*(\d+%)", out, re.M)
        info["wifi"] = m[1].strip() if m else ""
        info["signal"] = sig[1] if sig else ""
    except Exception:
        pass
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=1.5).close()
        info["online"] = True
    except OSError:
        info["online"] = False
    return info


# ------------------------------------------------------------ everything at once, for the app
def state() -> dict:
    v = volume()
    return {"volume": v.get("level"), "muted": v.get("muted"), "mic_muted": mic_muted(), "dark": dark_mode(),
            "windows": windows()}


# ------------------------------------------------------------ power plan (game mode)
def power_plan() -> str:
    """The active power plan's id."""
    out = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=8,
                         creationflags=0x08000000).stdout
    m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", out, re.I)
    return m[0] if m else ""


def set_power_plan(plan: str) -> bool:
    """plan: an id, or "high" for High performance. False when this PC doesn't have it (many laptops)."""
    target = "SCHEME_MIN" if plan == "high" else plan
    r = subprocess.run(["powercfg", "/setactive", target], capture_output=True, text=True, timeout=8, creationflags=0x08000000)
    return r.returncode == 0
