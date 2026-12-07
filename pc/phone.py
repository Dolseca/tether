"""The phone, as the PC sees it: its notifications, battery and ringer, and things the PC asks it to do.

The Android app's background link (a notification listener the user turns on once) sends notifications and
status here, and keeps one long-poll open to pick up commands: reply to a message, change the ringer or
Do Not Disturb, dismiss a notification, open a link, decline or answer a call. Notifications are never written
to disk: they live in memory and are gone when Tether restarts. Only the apps you pick are sent at all (the phone
filters them); the list of app names on the phone is kept so you can pick.
"""
import asyncio
import json
import re
import time

import config

MAX_NOTIFS = 80
APPS_PATH = config.DATA_DIR / "phone_apps.json"
MESSAGING = re.compile(r"whatsapp|telegram|messag|messenger|signal|sms|mms|discord|instagram|snapchat|viber|slack|teams|"
                       r"dialer|incallui|telecom|phone", re.I)


class Phone:
    def __init__(self):
        self.status: dict = {}            # battery, charging, ringer, dnd, model, t
        self.notifs: list = []            # newest first
        self.cmds: asyncio.Queue = None
        self.last_seen = 0.0
        self.low_battery_told = False
        self.call: dict = {}              # the call ringing now: {"key", "who", "app", "t"}
        try:
            self.apps: list = json.loads(APPS_PATH.read_text("utf-8"))   # [{"pkg", "app"}] on the phone
        except Exception:
            self.apps = []

    def queue(self) -> asyncio.Queue:
        if self.cmds is None:
            self.cmds = asyncio.Queue()
        return self.cmds

    # ------------------------------------------------------------ from the phone
    def online(self) -> bool:
        return time.time() - self.last_seen < 70

    def update_status(self, d: dict) -> dict:
        self.last_seen = time.time()
        for k in ("battery", "charging", "ringer", "dnd", "model", "listener"):
            if k in d:
                self.status[k] = d[k]
        self.status["t"] = time.time()
        return self.status

    def set_apps(self, apps: list) -> None:
        clean, seen = [], set()
        for a in apps[:600]:
            if isinstance(a, dict) and a.get("pkg") and a["pkg"] not in seen:
                seen.add(a["pkg"])
                clean.append({"pkg": str(a["pkg"])[:120], "app": str(a.get("app") or a["pkg"])[:60]})
        clean.sort(key=lambda a: a["app"].lower())
        if clean != self.apps:
            self.apps = clean
            APPS_PATH.parent.mkdir(parents=True, exist_ok=True)
            APPS_PATH.write_text(json.dumps(clean, ensure_ascii=False), "utf-8")

    @staticmethod
    def allowed(pkg: str, picked) -> bool:
        """picked: the apps you chose (None = messaging apps, until you choose)."""
        return bool(MESSAGING.search(pkg)) if picked is None else pkg in picked

    def keep_only(self, picked) -> None:
        self.notifs = [n for n in self.notifs if n.get("call") or self.allowed(n["pkg"], picked)]

    def add_notif(self, n: dict) -> dict:
        """A notification posted (or removed, with removed=true) on the phone. Returns the stored one."""
        self.last_seen = time.time()
        key = str(n.get("key", ""))[:300]
        self.notifs = [x for x in self.notifs if x["key"] != key]
        if self.call.get("key") == key and (n.get("removed") or n.get("call") != "ringing"):
            self.call = {}
        if n.get("removed"):
            return {}
        item = {
            "key": key,
            "app": str(n.get("app", ""))[:60],
            "pkg": str(n.get("pkg", ""))[:120],
            "title": str(n.get("title", ""))[:200],
            "text": str(n.get("text", ""))[:1000],
            "reply": bool(n.get("reply")),
            "call": str(n.get("call") or "")[:10],
            "t": float(n.get("t") or time.time()),
        }
        if item["call"] == "ringing":
            self.call = {"key": key, "who": item["title"] or item["text"] or "Someone", "app": item["app"], "t": time.time()}
        if not item["title"] and not item["text"]:
            return {}
        self.notifs.insert(0, item)
        del self.notifs[MAX_NOTIFS:]
        return item

    def is_message(self, n: dict) -> bool:
        return bool(MESSAGING.search(n.get("pkg", "") + " " + n.get("app", "")))

    # ------------------------------------------------------------ to the phone
    async def send(self, cmd: dict) -> None:
        await self.queue().put(cmd)

    async def wait(self, timeout: float = 50.0) -> list:
        """The phone's long-poll: commands waiting for it (or [] after `timeout`)."""
        q = self.queue()
        out = []
        try:
            out.append(await asyncio.wait_for(q.get(), timeout))
        except asyncio.TimeoutError:
            return []
        while not q.empty():
            out.append(q.get_nowait())
        return out

    # ------------------------------------------------------------ for Nova
    def find(self, who: str = "", app: str = "", need_reply: bool = False) -> list:
        w, a = (who or "").lower().strip(), (app or "").lower().strip()
        out = []
        for n in self.notifs:
            if need_reply and not n["reply"]:
                continue
            if a and a not in (n["app"] + " " + n["pkg"]).lower():
                continue
            if w and w not in (n["title"] + " " + n["text"]).lower():
                continue
            out.append(n)
        return out

    def summary(self, limit: int = 12) -> list:
        return self.summary_of(self.notifs, limit)

    @staticmethod
    def summary_of(items: list, limit: int = 12) -> list:
        return [{"key": n["key"], "app": n["app"], "from": n["title"], "text": n["text"][:300],
                 "minutes_ago": round((time.time() - n["t"]) / 60), "can_reply": n["reply"]} for n in items[:limit]]

    def public(self) -> dict:
        return {"online": self.online(), "status": self.status, "notifs": [n for n in self.notifs if n["call"] != "ringing"][:30],
                "call": self.call if self.call and time.time() - self.call["t"] < 90 else {}, "apps": self.apps}
