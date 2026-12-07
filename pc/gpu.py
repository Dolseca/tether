"""The NVIDIA graphics card's load, temperature and memory, read through the driver's own NVML library
(nvml.dll, installed with every NVIDIA driver). Reading it takes microseconds; no extra download, nothing runs
in the background. Other cards: stats() returns None.
"""
import ctypes
import os
import threading

_lib = None
_handle = None
_lock = threading.Lock()
_failed = False


class _Util(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _Mem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


def _init() -> bool:
    global _lib, _handle, _failed
    if _handle is not None:
        return True
    if _failed:
        return False
    for path in (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"),
                 r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll"):
        if os.path.exists(path):
            try:
                lib = ctypes.CDLL(path)
                if lib.nvmlInit_v2() != 0:
                    continue
                h = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)) != 0:
                    continue
                _lib, _handle = lib, h
                return True
            except OSError:
                continue
    _failed = True
    return False


def stats():
    """{"name", "load", "temp", "mem_used", "mem_total"} or None when there's no NVIDIA card."""
    with _lock:
        if not _init():
            return None
        try:
            u, m, t = _Util(), _Mem(), ctypes.c_uint()
            name = ctypes.create_string_buffer(96)
            _lib.nvmlDeviceGetUtilizationRates(_handle, ctypes.byref(u))
            _lib.nvmlDeviceGetMemoryInfo(_handle, ctypes.byref(m))
            _lib.nvmlDeviceGetTemperature(_handle, 0, ctypes.byref(t))
            _lib.nvmlDeviceGetName(_handle, name, 96)
            return {"name": name.value.decode(errors="replace").replace("NVIDIA ", ""), "load": u.gpu, "temp": t.value,
                    "mem_used": m.used, "mem_total": m.total}
        except Exception:
            return None


def sentence(ar: bool = False) -> str:
    s = stats()
    if not s:
        return "مش لاقي كارت شاشة NVIDIA." if ar else "I can't read the graphics card (it needs an NVIDIA card)."
    used, total = s["mem_used"] / 2**30, s["mem_total"] / 2**30
    if ar:
        return f"كارت الشاشة {s['name']}: شغال {s['load']} في المية، حرارته {s['temp']} درجة، ومستخدم {used:.1f} من {total:.0f} جيجا."
    return f"Your {s['name']} is at {s['load']} percent, {s['temp']} degrees, using {used:.1f} of {total:.0f} gigabytes of video memory."
