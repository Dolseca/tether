"""Loads and saves Tether's settings (pc/data/config.json).

The file is created on first run with a random pairing token and a random
ntfy topic. Both are secrets: anyone with the token can control this PC.
"""
import json
import os
import secrets
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("TETHER_DATA", HERE / "data"))
CONFIG_PATH = DATA_DIR / "config.json"
CLIPS_DIR = DATA_DIR / "clips"
WEB_DIR = HERE.parent / "web"

DEFAULTS = {
    "port": 8765,
    # Long random secret. Phone and PC browser must know it (the QR code carries it).
    "token": "",
    # Extra address the phone can use from anywhere, e.g. "https://my-pc.tailnet-name.ts.net"
    # (see README: Tailscale). Shown in the pairing QR when set.
    "public_url": "",
    # Free push notifications through ntfy (https://ntfy.sh). Install the ntfy app
    # on the phone and subscribe to this topic. Leave server as ntfy.sh or point it
    # at your own ntfy server.
    "ntfy": {
        "enabled": True,
        "server": "https://ntfy.sh",
        "topic": "",
        # Allow / Deny buttons on Claude permission notifications. Each button holds a
        # one-time code valid for that single request only, never the pairing token.
        "action_buttons": True,
    },
    # "always": push every Claude alert. "away": only while Away mode is on.
    "push_when": "always",
    # Where files sent from the phone are saved.
    "receive_dir": str(Path.home() / "Downloads" / "Tether"),
    # Sync the PC clipboard to the phone automatically.
    "clipboard_sync": True,
    "clipboard_history": 60,
    # How long a Claude permission request waits for an answer from the phone
    # (only while Away mode is on) before falling back to the normal prompt.
    "claude_approval_timeout": 300,
    # Folders the phone may start Claude Code in (Ask Claude tab).
    "claude_projects": [],
    # Buttons on the PC tab. Each runs a command on this PC. Only you can add them.
    "quick_actions": [
        {"name": "Task Manager", "command": "taskmgr"},
        {"name": "File Explorer", "command": "explorer"},
        {"name": "Downloads", "command": "explorer \"%USERPROFILE%\\Downloads\""},
    ],
    # Nova, the voice assistant.
    "assistant": {
        "name": "Nova",
        "user_name": "",            # what Nova calls you in briefings
        "voice": "en-US-AvaMultilingualNeural",
        "rate": "+12%",             # speaking speed, -50% .. +50%
        "pitch": "-2Hz",            # -20Hz .. +20Hz
        "model": "auto",            # auto (fast model, smarter one for hard questions), haiku, sonnet or opus
        "personality": "classic",   # classic, butler, bestie, sassy or minimal
        "web": True,                # let Nova search the web
        "speak_on_pc": False,       # also speak replies on the PC speakers
        "announce": True,           # say Claude Code alerts and reminders out loud
        "location": "",             # city for weather; empty = guess from the PC's internet address
        "language": "auto",         # what you speak: "auto" = English and Arabic, or en-US, en-GB, ar-EG, ar-SA, ...
        "idle_minutes": 30,         # close the AI process after this long unused (new conversation)
        "hotkey": "ctrl+alt+n",     # press anywhere on the PC and she listens (empty = off)
        # On-PC speech recognition (Whisper): "wake" = always listen for "Hey Nova" in the background,
        # model = base (fast), small (accurate) or medium (most accurate), follow_up = keep listening
        # for a few seconds after she asks you something.
        "listen": {"wake": True, "model": "small", "follow_up": True, "native": True, "device": ""},
        "briefing_time": "",        # e.g. "08:00": she gives your briefing by herself at that time
        # Things she tells you about without being asked.
        "alerts": {"battery": True, "disk": True, "cpu": True, "downloads": True},
        "downloads_dir": "",        # folder watched for finished downloads; empty = your Downloads
        # The phone: its speech is heard by the PC's Whisper (much better than the phone's own, and Arabic too)
        "hear_on_pc": True,
        # Phone notifications on the PC (needs the phone link on). phone_apps: the apps whose notifications the
        # phone sends (package names; None = messaging apps until you pick). phone_alerts: "all" pops them up on the
        # PC, "off" doesn't ("messages" is the old name for "all"). announce_phone: also say them out loud.
        # phone_calls: say who's calling, and let you decline or answer from the PC.
        "phone_apps": None,
        "phone_alerts": "all",
        "announce_phone": False,
        "phone_calls": True,
        # Gaming: while a game is in front, hold alerts and phone pop-ups until you stop (calls and your reminders
        # still come through) and free the AI's memory for the game. game_dnd: phone on Do Not Disturb while you
        # play. game_power: Windows' High performance power plan while you play.
        "game_mode": True,
        "game_dnd": False,
        "game_power": False,
        # Light mode: one AI process kept ready instead of two, speech models freed when not used for a while.
        "light_mode": True,
        # Remember which apps you use and for how long (kept on this PC only), for "what did I do today?".
        "activity": True,
    },
    # Updates from GitHub releases. With auto_install, Tether updates itself when nothing is running
    # (your settings and data are kept). A git clone updates with "git pull" instead.
    "update": {"repo": "Dolseca/tether", "auto_check": True, "auto_install": True, "check_hours": 6},
    # Lets the phone end processes from the PC tab.
    "allow_kill_process": True,
    # Lets the phone shut down / restart / sleep the PC.
    "allow_power": True,
}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    cfg = _merge(DEFAULTS, cfg)
    changed = not CONFIG_PATH.exists()
    if not cfg["token"]:
        cfg["token"] = secrets.token_urlsafe(24)
        changed = True
    if not cfg["ntfy"]["topic"]:
        cfg["ntfy"]["topic"] = "tether-" + secrets.token_hex(10)
        changed = True
    if cfg.get("schema", 0) < 3:  # 2.x installs: move to the new "auto" brain
        if cfg["assistant"].get("model") == "haiku":
            cfg["assistant"]["model"] = "auto"
        cfg["schema"] = 3
        changed = True
    if cfg.get("schema", 0) < 4:  # 3.2: she speaks a bit quicker unless you picked a speed yourself
        if cfg["assistant"].get("rate") in ("+0%", "+4%"):
            cfg["assistant"]["rate"] = "+12%"
        cfg["schema"] = 4
        changed = True
    if cfg.get("schema", 0) < 5:  # 3.3: "Hey Nova" on the PC is on unless you turned it off
        cfg["assistant"].setdefault("listen", {})["wake"] = True
        cfg["schema"] = 5
        changed = True
    if cfg.get("schema", 0) < 6:  # 3.4: she understands Arabic too (English + Arabic, picked per sentence)
        if cfg["assistant"].get("language") in ("en-US", "", None):
            cfg["assistant"]["language"] = "auto"
        cfg["schema"] = 6
        changed = True
    if changed:
        save(cfg)
    return cfg


def save(cfg: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_PATH)
