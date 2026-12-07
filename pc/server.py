"""Tether PC server.

Run:  python server.py          (or start-tether.bat)
Then scan the QR code it prints with your phone (same Wi-Fi, or Tailscale).
"""
import asyncio
import hashlib
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import time
import webbrowser
import winsound
from pathlib import Path

import qrcode
from aiohttp import WSMsgType, web
from PIL import Image

import activity
import apps
import assistant
import clipboard_win as clip
import config
import control
import gpu
import learn
import phone
import system
import listen
import mcp
import push
import updater
import voice
from claude_bridge import ClaudeBridge


def warm_apps():
    apps.all_apps()
    apps.refresh_in_background()

VERSION = "3.5.0"
URL_RE = re.compile(r"^\s*https?://\S+\s*$", re.I)
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
STATE_PATH = config.DATA_DIR / "state.json"


def lan_ip() -> str:
    """The home-network address (192.168.x / 10.x / 172.16-31.x), skipping VPN and link-local ones."""
    import ipaddress
    import psutil
    up = {n for n, s in psutil.net_if_stats().items() if s.isup}
    found = []
    for name, addrs in psutil.net_if_addrs().items():
        if name not in up or any(w in name.lower() for w in ("vpn", "virtual", "vethernet", "wsl", "hyper-v", "tailscale", "zerotier")):
            continue
        for a in addrs:
            if a.family != socket.AF_INET:
                continue
            ip = ipaddress.ip_address(a.address)
            if ip.is_private and not ip.is_loopback and not ip.is_link_local and ip not in ipaddress.ip_network("100.64.0.0/10"):
                found.append((0 if a.address.startswith("192.168.") else 1, a.address))
    if found:
        return sorted(found)[0][1]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.0.1", 1))  # no packet is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class Tether:
    def __init__(self):
        self.cfg = config.load()
        self.clients: set = set()
        self.clips: list = []          # newest first
        self.clip_files: dict = {}     # clip id -> [real paths] for copied files (never sent to clients)
        self.away = False
        self.ignore_seq = None
        self.bridge = ClaudeBridge(self)
        self.nova = assistant.Nova(self)
        self.hotkey = {"combo": "", "ok": False, "error": ""}
        self.updater = updater.Updater(self, VERSION)
        self.listener = listen.Listener(self)
        self.phone = phone.Phone()
        self.activity = activity.Activity(lambda: self.cfg["assistant"].get("activity", True))
        self.loop = None
        self._load_state()

    # ------------------------------------------------------------- state
    def _load_state(self):
        if STATE_PATH.exists():
            try:
                st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
                self.clips = [c for c in st.get("clips", []) if c.get("kind") != "files"]
                self.bridge.events = st.get("claude_events", [])
                self.away = st.get("away", False)
                self.nova.history = st.get("nova_history", [])
                self.nova.reminders = st.get("reminders", [])
            except Exception as e:
                print(f"[state] could not read state.json: {e}")

    def save_state(self):
        st = {"clips": [c for c in self.clips if c.get("kind") != "files"],
              "claude_events": self.bridge.events, "away": self.away,
              "nova_history": self.nova.history, "reminders": self.nova.reminders}
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(st), encoding="utf-8")
        tmp.replace(STATE_PATH)

    def urls(self) -> dict:
        port = self.cfg["port"]
        return {"lan": f"http://{lan_ip()}:{port}", "local": f"http://localhost:{port}",
                "public": self.cfg.get("public_url", "").rstrip("/")}

    def base_url(self) -> str:
        u = self.urls()
        return u["public"] or u["lan"]

    def should_push(self) -> bool:
        return self.cfg.get("push_when", "always") == "always" or self.away

    async def push(self, title, message, **kw):
        return await push.send(self.cfg, title, message, **kw)

    async def broadcast(self, msg: dict):
        data = json.dumps(msg)
        for ws in list(self.clients):
            try:
                await ws.send_str(data)
            except Exception:
                self.clients.discard(ws)

    def public_state(self) -> dict:
        return {
            "version": VERSION, "host": control.stats()["host"], "clips": self.clips,
            "app": "pc" if os.environ.get("TETHER_APP") else "",
            "claude_events": self.bridge.events[:50],
            "pending": [p.public() for p in self.bridge.pending.values()],
            "runs": [r.summary() for r in reversed(list(self.bridge.runs.values()))],
            "away": self.away, "urls": self.urls(), "update": self.updater.public(),
            "settings": {
                "clipboard_sync": self.cfg["clipboard_sync"],
                "push_when": self.cfg.get("push_when", "always"),
                "ntfy_enabled": self.cfg["ntfy"]["enabled"],
                "ntfy_server": self.cfg["ntfy"]["server"],
                "ntfy_topic": self.cfg["ntfy"]["topic"],
                "claude_projects": self.cfg["claude_projects"],
                "receive_dir": self.cfg["receive_dir"],
                "allow_power": self.cfg["allow_power"],
            },
            "actions": [a["name"] for a in self.cfg["quick_actions"]],
            "nova": {
                "history": self.nova.history[-40:], "reminders": self.nova.reminders,
                "memory": assistant.load_memory(), "settings": self.cfg["assistant"],
                "voices": voice.VOICES, "neural_voice": voice.edge_tts is not None,
                "ai": shutil.which("claude") is not None,
                "lists": assistant.load_lists(), "routines": assistant.load_routines(),
                "personalities": [{"id": k, "label": v[0]} for k, v in assistant.PERSONALITIES.items()],
                "hotkey": {k: self.hotkey[k] for k in ("combo", "ok", "error")},
                "listen": self.listener.public(),
                "learned": learn.summary(),
                "game": self.nova.game_public(),
            },
            "phone": self.phone.public(),
            "activity": self.activity.public(),
        }

    # ------------------------------------------------------------- hotkey
    def start_hotkey(self):
        """Global shortcut (default Ctrl+Alt+N): pops up the mini assistant window, listening."""
        self.stop_hotkey()
        combo = (self.cfg["assistant"].get("hotkey") or "").strip().lower()
        self.hotkey = {"combo": combo, "ok": False, "error": ""}
        if not combo:
            return
        try:
            control.parse_hotkey(combo)
        except ValueError as e:
            self.hotkey["error"] = str(e)
            return
        flag = self.hotkey
        threading.Thread(target=control.hotkey_loop, args=(combo, self.summon, flag), daemon=True).start()
        for _ in range(20):
            if flag.get("ok") or flag.get("error"):
                break
            time.sleep(0.02)

    def stop_hotkey(self):
        control.stop_hotkey(self.hotkey)

    def summon(self):
        """Runs on the hotkey thread. With the speech engine installed she just listens (a chime, no window);
        otherwise the engine is fetched in the background and the small Nova window listens this time."""
        name = self.cfg["assistant"]["name"]
        if self.cfg["assistant"].get("listen", {}).get("native", True):
            if listen.pack_ready() or listen._importable():
                self.listener.listen_once()
                return
            if self.listener.state not in ("installing", "loading"):
                control.toast(name, "Setting up on-PC speech recognition (one time, a minute or two). Using the pop-up for now.")
                self.listener.install()
        if control.focus_window(f"{name} · Tether"):
            asyncio.run_coroutine_threadsafe(self.broadcast({"type": "summon"}), self.loop)
        else:
            control.open_app_window(f"http://localhost:{self.cfg['port']}/?mini=1&listen=1#t={self.cfg['token']}")

    # ------------------------------------------------------------- clips
    async def add_clip(self, item: dict, files=None) -> dict:
        item = {"id": secrets.token_hex(5), "ts": time.time(), **item}
        if item.get("kind") == "text":
            item["is_link"] = bool(URL_RE.match(item["text"]))
        if files:
            self.clip_files[item["id"]] = files
        self.clips.insert(0, item)
        limit = int(self.cfg.get("clipboard_history", 60))
        for old in self.clips[limit:]:
            self.clip_files.pop(old["id"], None)
            (config.CLIPS_DIR / f"{old['id']}.png").unlink(missing_ok=True)
        del self.clips[limit:]
        self.save_state()
        await self.broadcast({"type": "clip", "clip": item})
        return item

    def _same_as_latest(self, kind: str, key: str) -> bool:
        return bool(self.clips) and self.clips[0].get("kind") == kind and self.clips[0].get("hash") == key

    async def watch_clipboard(self):
        last = clip.sequence()
        while True:
            await asyncio.sleep(0.4)
            try:
                seq = clip.sequence()
                if seq == last:
                    continue
                last = seq
                if seq == self.ignore_seq or not self.cfg["clipboard_sync"]:
                    continue
                await asyncio.sleep(0.15)  # let the copying app finish writing all formats
                kind, value = await asyncio.to_thread(clip.read)
                if kind == "text":
                    h = hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()
                    if not self._same_as_latest("text", h):
                        await self.add_clip({"kind": "text", "text": value[:100_000], "source": "pc", "hash": h})
                elif kind == "image":
                    buf = io.BytesIO()
                    await asyncio.to_thread(value.save, buf, "PNG")
                    h = hashlib.sha1(buf.getvalue()).hexdigest()
                    if not self._same_as_latest("image", h):
                        cid = secrets.token_hex(5)
                        (config.CLIPS_DIR / f"{cid}.png").write_bytes(buf.getvalue())
                        item = {"id": cid, "kind": "image", "source": "pc", "hash": h,
                                "w": value.width, "h": value.height}
                        await self.add_clip(item)
                elif kind == "files":
                    paths = [p for p in value if Path(p).is_file()][:20]
                    h = hashlib.sha1("|".join(paths).encode()).hexdigest()
                    if paths and not self._same_as_latest("files", h):
                        meta = [{"name": Path(p).name, "size": Path(p).stat().st_size,
                                 "image": Path(p).suffix.lower() in IMAGE_EXT} for p in paths]
                        await self.add_clip({"kind": "files", "files": meta, "source": "pc", "hash": h}, files=paths)
            except Exception as e:
                print(f"[clipboard] {e}")
                await asyncio.sleep(1)

    async def stats_loop(self):
        control.stats()  # prime cpu_percent
        n = 0
        while True:
            await asyncio.sleep(3)
            n += 1
            if self.clients and n % 20 == 0:   # your day on the PC, once a minute
                await self.broadcast({"type": "activity", "activity": self.activity.public()})
            if self.clients:
                st = await asyncio.to_thread(control.stats)
                st["gpu"] = gpu.stats()
                await self.broadcast({"type": "stats", "stats": st})


T: Tether = None  # set in main()


# ------------------------------------------------------------------ auth
def _token_ok(request: web.Request) -> bool:
    given = request.headers.get("X-Tether-Token") or request.query.get("t") or ""
    return secrets.compare_digest(given.encode(), T.cfg["token"].encode())


@web.middleware
async def auth_mw(request: web.Request, handler):
    p = request.path
    if (p.startswith("/api/") or p in ("/ws", "/mcp")) and p != "/api/hello" and not _token_ok(request):
        return web.json_response({"error": "not paired: open the pairing link or scan the QR code"}, status=401)
    try:
        resp = await handler(request)
    except web.HTTPException:
        raise
    except (ValueError, RuntimeError, OSError, LookupError) as e:
        return web.json_response({"error": str(e).strip("'\"")}, status=400)
    if isinstance(resp, web.StreamResponse) and p.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def ok(**kw):
    return web.json_response({"ok": True, **kw})


async def body(request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


# ---------------------------------------------------------------- static
async def index(request):
    # asset links carry the version and the file's age, so every device loads the new app right after an update
    html = (config.WEB_DIR / "index.html").read_text(encoding="utf-8")

    def stamp(m):
        try:
            t = int((config.WEB_DIR / m[1].removeprefix("/assets/")).stat().st_mtime)
        except OSError:
            t = 0
        return f'{m[1]}?v={VERSION}-{t}"'
    html = re.sub(r'(/assets/[\w./-]+\.(?:js|css))"', stamp, html)
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-cache"})


async def sw(request):
    return web.FileResponse(config.WEB_DIR / "sw.js",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


async def manifest(request):
    return web.FileResponse(config.WEB_DIR / "manifest.webmanifest",
                            headers={"Content-Type": "application/manifest+json"})


# ------------------------------------------------------------------ API
async def api_state(request):
    return web.json_response(T.public_state())


async def api_clip_post(request):
    """Phone -> PC clipboard. JSON {text} or multipart with an image in 'file'."""
    if request.content_type.startswith("multipart/"):
        reader = await request.multipart()
        part = await reader.next()
        while part is not None and part.name != "file":
            part = await reader.next()
        if part is None:
            raise ValueError("no file")
        data = await part.read(decode=False)
        img = Image.open(io.BytesIO(data))
        img.load()
        T.ignore_seq = await asyncio.to_thread(clip.write_image, img)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        cid = secrets.token_hex(5)
        (config.CLIPS_DIR / f"{cid}.png").write_bytes(buf.getvalue())
        item = await T.add_clip({"id": cid, "kind": "image", "source": "phone",
                                 "hash": hashlib.sha1(buf.getvalue()).hexdigest(), "w": img.width, "h": img.height})
        return ok(clip=item)
    d = await body(request)
    text = str(d.get("text", ""))
    if not text:
        raise ValueError("empty text")
    T.ignore_seq = await asyncio.to_thread(clip.write_text, text)
    item = await T.add_clip({"kind": "text", "text": text[:100_000], "source": "phone",
                             "hash": hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()})
    if d.get("open") and item.get("is_link"):
        control.open_url(text.strip())
    return ok(clip=item)


def _find_clip(cid: str) -> dict:
    for c in T.clips:
        if c["id"] == cid:
            return c
    raise web.HTTPNotFound()


async def api_clip_image(request):
    cid = request.match_info["cid"]
    path = config.CLIPS_DIR / f"{cid}.png"
    if not re.fullmatch(r"[0-9a-f]{10}", cid) or not path.exists():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


async def api_clip_file(request):
    paths = T.clip_files.get(request.match_info["cid"])
    i = int(request.query.get("i", 0))
    if not paths or not (0 <= i < len(paths)) or not Path(paths[i]).is_file():
        raise web.HTTPNotFound()
    p = Path(paths[i])
    disp = "inline" if request.query.get("inline") else "attachment"
    return web.FileResponse(p, headers={"Content-Disposition": f'{disp}; filename="{p.name}"'})


async def api_clip_copy(request):
    """Put an old history item back on the PC clipboard."""
    c = _find_clip(request.match_info["cid"])
    if c["kind"] == "text":
        T.ignore_seq = await asyncio.to_thread(clip.write_text, c["text"])
    elif c["kind"] == "image":
        img = Image.open(config.CLIPS_DIR / f"{c['id']}.png")
        img.load()
        T.ignore_seq = await asyncio.to_thread(clip.write_image, img)
    else:
        raise ValueError("files can't be re-copied")
    return ok()


async def api_clip_delete(request):
    cid = request.match_info.get("cid")
    keep = [] if cid is None else [c for c in T.clips if c["id"] != cid]
    for c in T.clips:
        if c not in keep:
            (config.CLIPS_DIR / f"{c['id']}.png").unlink(missing_ok=True)
            T.clip_files.pop(c["id"], None)
    T.clips = keep
    T.save_state()
    await T.broadcast({"type": "clips", "clips": T.clips})
    return ok()


async def api_files(request):
    """Phone -> PC file transfer into the receive folder."""
    dest = Path(T.cfg["receive_dir"])
    dest.mkdir(parents=True, exist_ok=True)
    reader = await request.multipart()
    saved = []
    async for part in reader:
        if not part.filename:
            continue
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(part.filename).name) or "file"
        target = dest / name
        n = 1
        while target.exists():
            target = dest / f"{Path(name).stem} ({n}){Path(name).suffix}"
            n += 1
        with open(target, "wb") as f:
            while chunk := await part.read_chunk(1 << 20):
                f.write(chunk)
        saved.append({"name": target.name, "size": target.stat().st_size})
    if saved:
        control.toast("Tether", f"Received {len(saved)} file(s) from phone: " + ", ".join(s["name"] for s in saved))
        await T.broadcast({"type": "files_received", "files": saved, "dir": str(dest)})
    return ok(saved=saved)


async def api_open_folder(request):
    control.open_folder(T.cfg["receive_dir"])
    return ok()


async def api_open_url(request):
    control.open_url(str((await body(request)).get("url", "")).strip())
    return ok()


async def api_key(request):
    d = await body(request)
    control.press(str(d.get("combo", "")), int(d.get("repeat", 1)))
    return ok()


async def api_type(request):
    control.type_text(str((await body(request)).get("text", ""))[:5000])
    return ok()


async def api_power(request):
    if not T.cfg["allow_power"]:
        raise PermissionError("power controls are turned off in config.json")
    control.power(str((await body(request)).get("action", "")))
    return ok()


async def api_screen(request):
    w = min(int(request.query.get("w", 1600)), 3840)
    data = await asyncio.to_thread(control.screenshot_jpeg, w)
    return web.Response(body=data, content_type="image/jpeg")


async def api_stats(request):
    return web.json_response(await asyncio.to_thread(control.stats))


async def api_processes(request):
    return web.json_response(await asyncio.to_thread(control.processes))


async def api_sys(request):
    st = await asyncio.to_thread(system.state)
    if request.query.get("brightness"):
        st["brightness"] = await asyncio.to_thread(system.brightness)
    return web.json_response(st)


# ------------------------------------------------------------------ hearing on the PC for the phone
async def api_hear(request):
    """Speech recorded on the phone (16 kHz mono 16-bit PCM, or any audio file), heard by the PC's Whisper.
    ?ask=1 also hands the words to Nova. Returns {"text", "lang"}."""
    data = await request.read()
    if len(data) < 3200 or len(data) > 16_000_000:
        raise ValueError("no speech in that recording")
    if not (listen.pack_ready() or listen._importable()):
        if T.listener.state not in ("installing", "loading"):
            T.listener.install()
        return web.json_response({"error": "The PC's speech engine is still being set up", "installing": True}, status=503)
    listen.activate_pack()
    np = listen.np
    if (request.content_type or "").startswith("audio/l16") or request.content_type == "application/octet-stream":
        audio = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype("float32") / 32768.0
    else:
        audio = await asyncio.to_thread(_decode_audio, data)
    r = await asyncio.to_thread(T.listener.hear, audio)
    if r["text"] and request.query.get("ask"):
        asyncio.create_task(T.nova.handle(r["text"], "phone", str(request.query.get("origin", ""))[:40],
                                          speak_pc=request.query.get("speak") == "pc", spoken=True))
    return web.json_response(r)


def _decode_audio(data: bytes):
    import io
    import av
    np = listen.np
    with av.open(io.BytesIO(data)) as box:
        rs = av.AudioResampler(format="flt", layout="mono", rate=16000)
        parts = [r.to_ndarray()[0] for f in box.decode(audio=0) for r in rs.resample(f)]
    return np.concatenate(parts).astype("float32") if parts else np.zeros(0, dtype="float32")


# ------------------------------------------------------------------ what Nova learned
async def api_learn(request):
    return web.json_response(learn.summary())


async def api_learn_post(request):
    d = await body(request)
    op = str(d.get("op", ""))
    if op == "add_word":
        learn.add_word(str(d.get("word", "")))
    elif op == "remove_word":
        learn.remove_word(str(d.get("word", "")))
    elif op == "add_fix":
        if not learn.add_fix(str(d.get("heard", "")), str(d.get("meant", ""))):
            raise ValueError("give what was heard and what you meant (different words)")
    elif op == "remove_fix":
        learn.remove_fix(str(d.get("heard", "")))
    elif op == "fix_message":
        pairs = learn.learn_correction(str(d.get("before", "")), str(d.get("after", "")))
        await T.broadcast({"type": "learned", "learned": learn.summary()})
        return ok(learned=[{"heard": h, "meant": m} for h, m in pairs], summary=learn.summary())
    elif op == "forget_habits":
        learn.forget_habits()
    else:
        raise ValueError(f"unknown op: {op}")
    await T.broadcast({"type": "learned", "learned": learn.summary()})
    return ok(summary=learn.summary())


# ------------------------------------------------------------------ the phone's background link
async def api_phone_status(request):
    st = T.phone.update_status(await body(request))
    await T.broadcast({"type": "phone", "phone": T.phone.public()})
    b = st.get("battery")
    if isinstance(b, (int, float)) and not st.get("charging"):
        if b <= 15 and not T.phone.low_battery_told:
            T.phone.low_battery_told = True
            await T.nova.notify(f"Your phone's battery is at {int(b)} percent.", "alert", "Phone battery", toast=True)
    elif st.get("charging") or (isinstance(b, (int, float)) and b > 25):
        T.phone.low_battery_told = False
    return ok()


async def api_phone_notif(request):
    d = await body(request)
    a = T.cfg["assistant"]
    picked = a.get("phone_apps")
    items = d.get("items") if isinstance(d.get("items"), list) else [d]
    added = []
    for n in items[:40]:
        n = n if isinstance(n, dict) else {}
        if not n.get("removed"):
            if n.get("call") and not a.get("phone_calls", True):
                continue
            if not n.get("call") and not T.phone.allowed(str(n.get("pkg", "")), picked):
                continue   # an app you didn't pick (an older phone app sends everything)
        item = T.phone.add_notif(n)
        if item:
            added.append(item)
    await T.broadcast({"type": "phone", "phone": T.phone.public()})
    if d.get("initial"):
        return ok()
    for item in added[:3]:
        who = item["title"] or item["app"]
        if item["call"] == "ringing":
            control.toast(f"{who} is calling", "Say “Hey Nova, decline” or “answer it”, or use the Sync tab.")
            T.nova.say_on_pc(f"{who} is calling." if not re.search("[\u0600-\u06FF]", who) else f"{who} بيتصل بيك.")
            continue
        if item["call"] == "active":
            continue
        if T.nova.gaming:   # holding it until the game ends
            T.nova.held.append(item)
            continue
        if a.get("phone_alerts", "all") != "off":
            control.toast(f"{item['app']}: {who}", item["text"][:180])
            if a.get("announce_phone", False):
                T.nova.say_on_pc(f"{item['app']} from {who}: {item['text'][:160]}")
    return ok()


async def api_activity(request):
    when = request.query.get("when", "today")
    if when == "week":
        return web.json_response(T.activity.week())
    return web.json_response(T.activity.day("yesterday" if when == "yesterday" else "today"))


async def api_activity_forget(request):
    T.activity.forget()
    await T.broadcast({"type": "activity", "activity": T.activity.public()})
    return ok()


async def api_phone_apps(request):
    """The phone's apps (names only), so you can pick which ones it sends notifications from."""
    apps = (await body(request)).get("apps")
    if isinstance(apps, list):
        T.phone.set_apps(apps)
        await T.broadcast({"type": "phone", "phone": T.phone.public()})
    return ok()


async def api_phone_wait(request):
    """The phone's long-poll for things to do (reply, ringer, open a link...). Also its heartbeat."""
    q = request.query
    st = {}
    if q.get("battery", "").isdigit():
        st["battery"] = int(q["battery"])
    if q.get("charging") in ("0", "1"):
        st["charging"] = q["charging"] == "1"
    if q.get("ringer"):
        st["ringer"] = q["ringer"][:12]
    if q.get("dnd") in ("0", "1"):
        st["dnd"] = q["dnd"] == "1"
    was_online = T.phone.online()
    if st:
        T.phone.update_status(st)
    else:
        T.phone.last_seen = time.time()
    if not was_online:
        await T.broadcast({"type": "phone", "phone": T.phone.public()})
    cmds = await T.phone.wait(50)
    return web.json_response({"cmds": cmds, "apps": T.cfg["assistant"].get("phone_apps")})


async def api_phone_cmd(request):
    """From the PC app: tell the phone to do something now."""
    d = await body(request)
    op = str(d.get("op", ""))
    if op not in ("reply", "ringer", "dnd", "dismiss", "open", "ring", "stop_ring", "status", "call", "apps"):
        raise ValueError(f"unknown phone command: {op}")
    if op == "call" and d.get("action") not in ("decline", "answer"):
        raise ValueError("action must be decline or answer")
    if op == "reply" and not str(d.get("text", "")).strip():
        raise ValueError("type a reply")
    await T.phone.send({k: v for k, v in d.items() if k in ("op", "key", "text", "mode", "on", "url", "action")})
    return ok(online=T.phone.online())


async def api_sys_net(request):
    return web.json_response(await asyncio.to_thread(system.network))


async def api_sys_post(request):
    """One PC setting at a time: {"op": "volume"|"mute"|"mic"|"brightness"|"dark"|"window"|"desktop"|"settings", ...}."""
    d = await body(request)
    op = str(d.get("op", ""))
    if op == "volume":
        return ok(volume=await asyncio.to_thread(system.set_volume, int(d.get("level", 50))))
    if op == "mute":
        return ok(muted=await asyncio.to_thread(system.set_speaker_mute, d.get("on")))
    if op == "mic":
        return ok(mic_muted=await asyncio.to_thread(system.set_mic_mute, d.get("on")))
    if op == "brightness":
        return ok(brightness=await asyncio.to_thread(system.set_brightness, int(d.get("level", 50))))
    if op == "dark":
        return ok(dark=await asyncio.to_thread(system.set_dark_mode, bool(d.get("on"))))
    if op == "window":
        action = str(d.get("action", ""))
        if action == "close" and not T.cfg["allow_kill_process"]:
            raise PermissionError("closing apps is turned off in config.json")
        w = await asyncio.to_thread(system.window_action, int(d.get("id", 0)), action)
        return ok(window=w)
    if op == "desktop":
        await asyncio.to_thread(system.show_desktop)
        return ok()
    if op == "settings":
        return ok(page=await asyncio.to_thread(system.open_settings, str(d.get("page", ""))))
    raise ValueError(f"unknown op: {op}")


async def api_kill(request):
    if not T.cfg["allow_kill_process"]:
        raise PermissionError("ending processes is turned off in config.json")
    n = control.kill(str((await body(request)).get("name", "")))
    return ok(killed=n)


async def api_action(request):
    i = int(request.match_info["i"])
    acts = T.cfg["quick_actions"]
    if not 0 <= i < len(acts):
        raise web.HTTPNotFound()
    control.run_quick_action(acts[i]["command"])
    return ok()


async def api_away(request):
    T.away = bool((await body(request)).get("on"))
    T.save_state()
    await T.broadcast({"type": "away", "on": T.away})
    return ok(away=T.away)


async def api_ring(request):
    target = (await body(request)).get("target", "phone")
    if target == "phone":
        await T.broadcast({"type": "ring"})
        await T.push("Find my phone", "Your PC is looking for this phone.", tags=["loud_sound"], priority=5)
    else:
        control.toast("Tether", "Your phone is looking for this PC")

        def beep():
            for _ in range(6):
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                time.sleep(0.6)
        asyncio.get_running_loop().run_in_executor(None, beep)
    return ok()


async def api_test_push(request):
    sent = await T.push("Tether works", "Push notifications reach this phone.", tags=["tada"])
    return ok(sent=sent)


async def api_settings(request):
    d = await body(request)
    if "clipboard_sync" in d:
        T.cfg["clipboard_sync"] = bool(d["clipboard_sync"])
    if d.get("push_when") in ("always", "away"):
        T.cfg["push_when"] = d["push_when"]
    if "ntfy_enabled" in d:
        T.cfg["ntfy"]["enabled"] = bool(d["ntfy_enabled"])
    if "claude_projects" in d:
        projects = [str(p).strip() for p in d["claude_projects"] if str(p).strip()]
        bad = [p for p in projects if not Path(p).is_dir()]
        if bad:
            raise ValueError("folder not found: " + ", ".join(bad))
        T.cfg["claude_projects"] = projects
    config.save(T.cfg)
    await T.broadcast({"type": "state", "state": T.public_state()})
    return ok()


PAIR = {"code": "", "exp": 0.0, "tries": 0}


async def api_hello(request):
    """Public: lets the phone app find this PC on the Wi-Fi. Says nothing secret."""
    return web.json_response({"app": "tether", "host": socket.gethostname(), "version": VERSION,
                              "name": T.cfg["assistant"]["name"]})


async def api_pair_code(request):
    """A 6-digit code, good for 5 minutes, that the phone app trades for the token."""
    PAIR.update(code=f"{secrets.randbelow(10**6):06d}", exp=time.time() + 300, tries=0)
    return ok(code=PAIR["code"], expires=PAIR["exp"], app_link=app_link())


def app_link(base: str = "") -> str:
    u = T.urls()
    from urllib.parse import quote
    return (f"tether://pair?u={quote(base or u['lan'], safe='')}&t={T.cfg['token']}"
            + (f"&p={quote(u['public'], safe='')}" if u["public"] else ""))


async def pair_claim(request):
    d = await body(request)
    code = str(d.get("code", "")).strip()
    live = PAIR["code"] and time.time() < PAIR["exp"]
    if not live:
        await asyncio.sleep(1)
        return web.json_response({"error": "no pairing code is active: on the PC open Settings > Pair another device > Show a pairing code"}, status=403)
    if not secrets.compare_digest(code.encode(), PAIR["code"].encode()):
        PAIR["tries"] += 1
        if PAIR["tries"] >= 5:
            PAIR.update(code="", exp=0)
        await asyncio.sleep(1)
        return web.json_response({"error": "wrong code"}, status=403)
    PAIR.update(code="", exp=0)
    who = str(d.get("device", "a phone"))[:40]
    await T.broadcast({"type": "toast", "text": f"Paired with {who}"})
    return web.json_response({"ok": True, "token": T.cfg["token"], "port": T.cfg["port"], "urls": T.urls(),
                              "host": socket.gethostname(), "name": T.cfg["assistant"]["name"]})


async def api_pair_app_qr(request):
    img = qrcode.make(app_link(request.query.get("base", "")), box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return web.Response(body=buf.getvalue(), content_type="image/png", headers={"Cache-Control": "no-store"})


async def api_quit(request):
    """The Windows app's Quit: stop Claude brains and the hotkey cleanly, then exit."""
    async def bye():
        await asyncio.sleep(0.2)
        T.stop_hotkey()
        T.listener.stop()
        await T.nova.stop_brains()
        os._exit(0)
    asyncio.create_task(bye())
    return ok()


async def api_listen(request):
    """The PC app's mic button: listen once with the on-PC speech engine."""
    if listen.pack_ready() or listen._importable():
        T.listener.listen_once()
        return ok(native=True)
    if T.listener.state not in ("installing", "loading"):
        T.listener.install()
    return ok(native=False, listen=T.listener.public())


async def api_summon(request):
    await asyncio.to_thread(T.summon)
    return ok()


async def api_pair_qr(request):
    url = (request.query.get("base") or T.base_url()) + "/#t=" + T.cfg["token"]
    img = qrcode.make(url, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return web.Response(body=buf.getvalue(), content_type="image/png", headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------- Claude
async def api_claude_hook(request):
    return web.json_response(await T.bridge.hook_event(await body(request)))


async def api_claude_permission(request):
    return web.json_response(await T.bridge.permission_request(await body(request)))


async def api_claude_decide(request):
    d = await body(request)
    if not T.bridge.decide(str(d.get("id", "")), str(d.get("behavior", "")), str(d.get("message", ""))):
        raise ValueError("that request already ended")
    return ok()


async def decide_nonce(request):
    """Allow / Deny buttons in the ntfy notification. Protected by a one-time code, not the token."""
    m = request.match_info
    done = T.bridge.decide(m["rid"], m["behavior"], nonce=m["nonce"])
    return web.Response(text="Done" if done else "Expired", status=200 if done else 410)


async def api_claude_run(request):
    d = await body(request)
    cwd = str(d.get("cwd", "")).strip()
    if cwd not in T.cfg["claude_projects"]:
        raise ValueError("add this folder in Settings > Claude projects first")
    prompt = str(d.get("prompt", "")).strip()
    if not prompt:
        raise ValueError("write a prompt")
    run = await T.bridge.start_run(prompt, cwd, str(d.get("mode", "default")), str(d.get("resume", "")))
    return ok(run=run.summary())


async def api_claude_run_get(request):
    run = T.bridge.runs.get(request.match_info["rid"])
    if not run:
        raise web.HTTPNotFound()
    return web.json_response({"run": run.summary(), "events": run.events})


async def api_claude_run_stop(request):
    return ok(stopped=await T.bridge.stop_run(request.match_info["rid"]))


async def api_claude_events_clear(request):
    T.bridge.events.clear()
    T.save_state()
    await T.broadcast({"type": "state", "state": T.public_state()})
    return ok()


# ----------------------------------------------------------------- Nova
async def api_nova(request):
    d = await body(request)
    text = str(d.get("text", "")).strip()
    if not text:
        raise ValueError("say something")
    device = "pc" if d.get("device") == "pc" else "phone"
    asyncio.create_task(T.nova.handle(text, device, str(d.get("origin", ""))[:40], speak_pc=d.get("speak") == "pc",
                                      spoken=bool(d.get("spoken"))))
    return ok()


async def api_weather(request):
    try:
        return web.json_response(await assistant.weather(T.cfg["assistant"].get("location", "")))
    except Exception as e:
        return web.json_response({"error": f"weather unavailable: {e}"}, status=503)


async def api_list_add(request):
    d = await body(request)
    ln = assistant.list_name(str(d.get("list", "")))
    item = str(d.get("item", "")).strip()[:200]
    if not item:
        raise ValueError("write something")
    lists = assistant.load_lists()
    if item not in lists.setdefault(ln, []):
        lists[ln].append(item)
    assistant.save_lists(lists)
    await T.broadcast({"type": "lists", "lists": assistant.load_lists()})
    return ok()


async def api_list_delete(request):
    ln, i = request.match_info["name"], int(request.match_info["i"])
    lists = assistant.load_lists()
    if ln in lists and 0 <= i < len(lists[ln]):
        lists[ln].pop(i)
        assistant.save_lists(lists)
    await T.broadcast({"type": "lists", "lists": assistant.load_lists()})
    return ok()


async def api_routines(request):
    d = await body(request)
    routines = assistant.save_routines(list(d.get("routines") or []))
    await T.broadcast({"type": "routines", "routines": routines})
    return ok(routines=routines)


async def api_tts(request):
    a = T.cfg["assistant"]
    text = voice.clean_for_speech(request.query.get("text", ""))
    v = request.query.get("voice") or a["voice"]
    rate = request.query.get("rate") or a["rate"]
    pitch = request.query.get("pitch") or a["pitch"]
    if not text:
        raise ValueError("no text")
    if v not in voice.VOICE_IDS or not re.fullmatch(r"[+-]\d{1,2}%", rate) or not re.fullmatch(r"[+-]\d{1,2}Hz", pitch):
        raise ValueError("bad voice settings")
    v = voice.voice_for(text, v, a.get("language", ""))
    path = voice.cached_path(text, v, rate, pitch)
    if path.exists():
        return web.FileResponse(path, headers={"Content-Type": "audio/mpeg", "Cache-Control": "private, max-age=86400"})
    gen = voice.stream(text, v, rate, pitch)
    try:
        first = await gen.__anext__()
    except Exception as e:
        return web.json_response({"error": f"neural voice unavailable: {e}"}, status=503)
    resp = web.StreamResponse(headers={"Content-Type": "audio/mpeg", "Cache-Control": "no-store"})
    await resp.prepare(request)
    await resp.write(first)
    try:
        async for chunk in gen:
            await resp.write(chunk)
    except (ConnectionResetError, asyncio.CancelledError):
        raise
    except Exception as e:
        print(f"[tts] {e}")
    await resp.write_eof()
    return resp


async def api_nova_settings(request):
    d = await body(request)
    a = T.cfg["assistant"]
    restart = False
    old_language = a.get("language")
    for k in ("name", "user_name", "location", "language"):
        if k in d:
            new = (str(d[k]).strip()[:60] or a[k]) if k == "name" else str(d[k]).strip()[:60]
            restart |= k == "name" and new != a[k]
            a[k] = new
    if d.get("voice") in voice.VOICE_IDS:
        a["voice"] = d["voice"]
    if "rate" in d and re.fullmatch(r"[+-]\d{1,2}%", str(d["rate"])):
        a["rate"] = d["rate"]
    if "pitch" in d and re.fullmatch(r"[+-]\d{1,2}Hz", str(d["pitch"])):
        a["pitch"] = d["pitch"]
    if d.get("model") in assistant.MODELS and d["model"] != a["model"]:
        a["model"] = d["model"]
        restart = True
    if d.get("personality") in assistant.PERSONALITIES and d["personality"] != a.get("personality"):
        a["personality"] = d["personality"]
        restart = True
    if "briefing_time" in d:
        bt = str(d["briefing_time"]).strip()
        if bt and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", bt):
            raise ValueError("briefing time must look like 08:00")
        a["briefing_time"] = bt
    if isinstance(d.get("alerts"), dict):
        a["alerts"] = {k: bool(d["alerts"].get(k, v)) for k, v in a.get("alerts", {}).items()}
    hotkey_changed = False
    if "hotkey" in d:
        hk = str(d["hotkey"]).strip().lower().replace(" ", "")
        if hk:
            control.parse_hotkey(hk)  # raises ValueError if it isn't a valid shortcut
        hotkey_changed = hk != a.get("hotkey")
        a["hotkey"] = hk
    for k in ("speak_on_pc", "announce", "web", "hear_on_pc", "announce_phone", "phone_calls", "game_mode", "game_dnd",
              "game_power", "light_mode", "activity"):
        if k in d:
            restart |= k in ("web", "light_mode") and bool(d[k]) != a.get(k)
            a[k] = bool(d[k])
    if d.get("phone_alerts") in ("messages", "all", "off"):
        a["phone_alerts"] = d["phone_alerts"]
    if "phone_apps" in d:
        pa = d["phone_apps"]
        if pa is not None and not (isinstance(pa, list) and all(isinstance(x, str) for x in pa)):
            raise ValueError("phone_apps must be a list of app ids")
        a["phone_apps"] = None if pa is None else sorted(set(x[:120] for x in pa))[:300]
        T.phone.keep_only(a["phone_apps"])
        await T.phone.send({"op": "sync"})   # wakes the phone's long-poll so it gets the new list now
    lc = a.setdefault("listen", {})
    listen_changed = False
    if "listen_wake" in d:
        listen_changed |= bool(d["listen_wake"]) != bool(lc.get("wake"))
        lc["wake"] = bool(d["listen_wake"])
    if d.get("listen_model") in listen.MODELS:
        listen_changed |= d["listen_model"] != lc.get("model", "small")
        lc["model"] = d["listen_model"]
    if "listen_follow_up" in d:
        lc["follow_up"] = bool(d["listen_follow_up"])
    if "listen_device" in d:
        dev = str(d["listen_device"])[:200]
        listen_changed |= dev != lc.get("device", "")
        lc["device"] = dev
    if a.get("language") != old_language:
        listen_changed = True
    config.save(T.cfg)
    if listen_changed:
        await asyncio.to_thread(T.listener.restart)
        if not lc.get("wake"):
            T.listener.install()   # get the chosen model ready for the mic button and the phone
    if restart:
        await T.nova.stop_brains()
        asyncio.create_task(T.nova.prewarm())
    if hotkey_changed:
        await asyncio.to_thread(T.start_hotkey)
        if T.hotkey["error"]:
            await T.broadcast({"type": "state", "state": T.public_state()})
            raise ValueError(f"shortcut not set: {T.hotkey['error']}")
    await T.broadcast({"type": "state", "state": T.public_state()})
    return ok()


async def api_update_check(request):
    return ok(update=await T.updater.check())


async def api_update_install(request):
    if not T.updater.latest:
        await T.updater.check()
    return ok(result=await T.updater.install())


async def api_update_settings(request):
    d = await body(request)
    for k in ("auto_check", "auto_install"):
        if k in d:
            T.cfg["update"][k] = bool(d[k])
    config.save(T.cfg)
    await T.broadcast({"type": "update", "update": T.updater.public()})
    return ok()


async def api_nova_reset(request):
    await T.nova.stop_brains()
    asyncio.create_task(T.nova.prewarm())
    T.nova.history.clear()
    T.save_state()
    await T.broadcast({"type": "nova_history", "history": []})
    return ok()


async def api_nova_stop(request):
    T.nova.stop_pc_speech()
    return ok()


async def api_reminder_delete(request):
    return ok(cancelled=await T.nova.cancel_reminder(request.match_info["rid"]))


async def api_memory_delete(request):
    i = int(request.match_info["i"])
    facts = assistant.load_memory()
    if 0 <= i < len(facts):
        facts.pop(i)
        assistant.save_memory(facts)
        await T.nova.stop_brains()  # reload memory into a fresh conversation
        asyncio.create_task(T.nova.prewarm())
    await T.broadcast({"type": "memory", "memory": facts})
    return ok()


# ------------------------------------------------------------ websocket
async def ws_handler(request):
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=8 * 1024 * 1024)
    await ws.prepare(request)
    T.clients.add(ws)
    await ws.send_str(json.dumps({"type": "state", "state": T.public_state()}))
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
                t = m.get("type")
                if t == "move":
                    control.mouse_move(float(m["dx"]), float(m["dy"]))
                elif t == "click":
                    control.mouse_click(m.get("button", "left"), bool(m.get("double")))
                elif t == "button":
                    control.mouse_button(m.get("button", "left"), bool(m.get("down")))
                elif t == "scroll":
                    control.mouse_scroll(float(m.get("dy", 0)), float(m.get("dx", 0)))
                elif t == "key":
                    control.press(str(m["combo"]), int(m.get("repeat", 1)))
                elif t == "text":
                    control.type_text(str(m["text"])[:5000])
            except Exception as e:
                await ws.send_str(json.dumps({"type": "error", "error": str(e)}))
    finally:
        T.clients.discard(ws)
    return ws


# ------------------------------------------------------------------ app
def build_app() -> web.Application:
    app = web.Application(middlewares=[auth_mw], client_max_size=512 * 1024 * 1024)
    r = app.router
    r.add_get("/", index)
    r.add_get("/sw.js", sw)
    r.add_get("/manifest.webmanifest", manifest)
    r.add_static("/assets/", config.WEB_DIR, append_version=False)
    r.add_get("/ws", ws_handler)
    r.add_post("/decide/{rid}/{nonce}/{behavior}", decide_nonce)
    r.add_get("/api/state", api_state)
    r.add_post("/api/clip", api_clip_post)
    r.add_get("/api/clip/{cid}/image", api_clip_image)
    r.add_get("/api/clip/{cid}/file", api_clip_file)
    r.add_post("/api/clip/{cid}/copy", api_clip_copy)
    r.add_delete("/api/clip/{cid}", api_clip_delete)
    r.add_delete("/api/clips", api_clip_delete)
    r.add_post("/api/files", api_files)
    r.add_post("/api/open_folder", api_open_folder)
    r.add_post("/api/open_url", api_open_url)
    r.add_post("/api/key", api_key)
    r.add_post("/api/type", api_type)
    r.add_post("/api/power", api_power)
    r.add_get("/api/screen.jpg", api_screen)
    r.add_get("/api/stats", api_stats)
    r.add_get("/api/processes", api_processes)
    r.add_post("/api/kill", api_kill)
    r.add_get("/api/sys", api_sys)
    r.add_post("/api/sys", api_sys_post)
    r.add_get("/api/sys/net", api_sys_net)
    r.add_post("/api/hear", api_hear)
    r.add_get("/api/learn", api_learn)
    r.add_post("/api/learn", api_learn_post)
    r.add_post("/api/phone/status", api_phone_status)
    r.add_post("/api/phone/notif", api_phone_notif)
    r.add_post("/api/phone/apps", api_phone_apps)
    r.add_get("/api/activity", api_activity)
    r.add_delete("/api/activity", api_activity_forget)
    r.add_get("/api/phone/wait", api_phone_wait)
    r.add_post("/api/phone/cmd", api_phone_cmd)
    r.add_post("/api/action/{i}", api_action)
    r.add_post("/api/away", api_away)
    r.add_post("/api/ring", api_ring)
    r.add_post("/api/test_push", api_test_push)
    r.add_post("/api/settings", api_settings)
    r.add_get("/api/pair.png", api_pair_qr)
    r.add_get("/api/pair_app.png", api_pair_app_qr)
    r.add_post("/api/pair/code", api_pair_code)
    r.add_post("/pair/claim", pair_claim)
    r.add_get("/api/hello", api_hello)
    r.add_post("/api/summon", api_summon)
    r.add_post("/api/listen", api_listen)
    r.add_post("/api/quit", api_quit)
    r.add_post("/api/claude/hook", api_claude_hook)
    r.add_post("/api/claude/permission", api_claude_permission)
    r.add_post("/api/claude/decide", api_claude_decide)
    r.add_post("/api/claude/run", api_claude_run)
    r.add_get("/api/claude/run/{rid}", api_claude_run_get)
    r.add_post("/api/claude/run/{rid}/stop", api_claude_run_stop)
    r.add_delete("/api/claude/events", api_claude_events_clear)
    r.add_post("/api/nova", api_nova)
    r.add_get("/api/tts", api_tts)
    r.add_get("/api/weather", api_weather)
    r.add_post("/api/lists", api_list_add)
    r.add_delete("/api/lists/{name}/{i}", api_list_delete)
    r.add_post("/api/routines", api_routines)
    r.add_post("/api/update/check", api_update_check)
    r.add_post("/api/update/install", api_update_install)
    r.add_post("/api/update/settings", api_update_settings)
    r.add_post("/api/nova/settings", api_nova_settings)
    r.add_post("/api/nova/reset", api_nova_reset)
    r.add_post("/api/nova/stop", api_nova_stop)
    r.add_delete("/api/reminder/{rid}", api_reminder_delete)
    r.add_delete("/api/memory/{i}", api_memory_delete)
    r.add_route("*", "/mcp", mcp.make_handler(lambda: T))

    async def on_start(app):
        T.loop = asyncio.get_running_loop()
        await asyncio.to_thread(T.start_hotkey)
        if T.hotkey["error"]:
            print(f"  Shortcut: {T.hotkey['error']}")
        elif T.hotkey["ok"]:
            print(f"  Press {T.hotkey['combo'].upper()} anywhere to talk to {T.cfg['assistant']['name']}.")
        app["tasks"] = [asyncio.create_task(T.watch_clipboard()), asyncio.create_task(T.stats_loop()),
                        asyncio.create_task(T.nova.loop()), asyncio.create_task(T.updater.loop()),
                        asyncio.create_task(announce_update())]
        asyncio.get_running_loop().run_in_executor(None, warm_apps)  # load the app and game index, rescan if old
        T.listener.apply()  # "Hey Nova" in the background, if it's on

        def on_app(info):   # watcher thread -> the event loop
            asyncio.run_coroutine_threadsafe(T.nova.app_opened(info), T.loop)

        def on_game(started, g):
            asyncio.run_coroutine_threadsafe(T.nova.game_started(g) if started else T.nova.game_ended(g), T.loop)
        T.activity.start(on_app, on_game)
        asyncio.get_running_loop().call_later(5, lambda: asyncio.ensure_future(T.nova.prewarm()))

    async def on_stop(app):
        for t in app["tasks"]:
            t.cancel()
        T.stop_hotkey()
        await T.nova.stop_brains()
        T.activity.save()
        learn.flush()
        for ws in list(T.clients):
            await ws.close()

    app.on_startup.append(on_start)
    app.on_shutdown.append(on_stop)
    return app


async def announce_update():
    """After an update: tell the user what's new (once)."""
    f = config.DATA_DIR / "just_updated.json"
    if not f.exists():
        return
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
    except Exception:
        return
    await asyncio.sleep(6)  # let phones reconnect first
    notes = re.sub(r"[#*`>\-]+", " ", d.get("notes", "")).split("\n")
    first = next((n.strip() for n in notes if n.strip()), "")
    await T.nova.notify(f"I've updated myself to version {d['to']}." + (f" New: {first[:200]}" if first else ""),
                        "update", "Updated", toast=True)


def print_pairing():
    urls = T.urls()
    phone = (urls["public"] or urls["lan"]) + "/#t=" + T.cfg["token"]
    qr = qrcode.QRCode(border=1)
    qr.add_data(phone)
    print("\n  Tether is running.\n")
    try:
        qr.print_ascii(invert=True)
    except Exception:
        pass
    print(f"  Phone: scan the QR code, or open  {phone}")
    print(f"  This PC:  {urls['local']}/#t={T.cfg['token']}")
    print(f"  Push notifications: install the ntfy app and subscribe to topic  {T.cfg['ntfy']['topic']}")
    print("  Keep the token secret. Ctrl+C to stop.\n")


def main():
    global T
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    mimetypes.add_type("application/manifest+json", ".webmanifest")
    mimetypes.add_type("text/javascript", ".js")
    T = Tether()
    if not os.environ.get("TETHER_APP"):   # the Windows app shows pairing in its own window
        print_pairing()
    if "--open" in sys.argv:
        webbrowser.open(f"{T.urls()['local']}/#t={T.cfg['token']}")
    web.run_app(build_app(), host="0.0.0.0", port=T.cfg["port"], print=None)


if __name__ == "__main__":
    main()
