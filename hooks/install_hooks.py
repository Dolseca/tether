"""Adds (or removes) the Tether hooks in your Claude Code user settings.

  python hooks/install_hooks.py            add / update
  python hooks/install_hooks.py --remove   take them out again

Backs up ~/.claude/settings.json first (settings.json.tether-backup).
Your other settings and hooks are kept as they are.
"""
import json
import shutil
import sys
from pathlib import Path

SETTINGS = Path.home() / ".claude" / "settings.json"
HOOK = Path(__file__).resolve().parent / "tether_hook.py"
MARK = "tether_hook.py"


def strip_ours(hooks: dict) -> None:
    for event in list(hooks):
        groups = []
        for g in hooks[event]:
            g["hooks"] = [h for h in g.get("hooks", []) if MARK not in h.get("command", "")]
            if g["hooks"]:
                groups.append(g)
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]


def main() -> None:
    settings = {}
    if SETTINGS.exists():
        text = SETTINGS.read_text(encoding="utf-8")
        settings = json.loads(text) if text.strip() else {}
        shutil.copy2(SETTINGS, SETTINGS.with_name("settings.json.tether-backup"))
    hooks = settings.setdefault("hooks", {})
    strip_ours(hooks)
    if "--remove" not in sys.argv:
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
            exe = exe.with_name("python.exe")   # hooks talk over stdin/stdout
        py = exe.as_posix()
        cmd = f'"{py}" "{HOOK.as_posix()}"'
        import os
        data_cfg = HOOK.parent.parent / "pc" / "data" / "config.json"
        if not data_cfg.exists():
            data_cfg = Path(os.environ.get("TETHER_DATA") or Path(os.environ.get("LOCALAPPDATA", "")) / "Tether" / "data") / "config.json"
        wait = 300
        if data_cfg.exists():
            wait = int(json.loads(data_cfg.read_text(encoding="utf-8")).get("claude_approval_timeout", 300))
        hooks.setdefault("Stop", []).append({"hooks": [{"type": "command", "command": cmd, "timeout": 10}]})
        hooks.setdefault("Notification", []).append({"hooks": [{"type": "command", "command": cmd, "timeout": 10}]})
        hooks.setdefault("PermissionRequest", []).append(
            {"matcher": "*", "hooks": [{"type": "command", "command": cmd, "timeout": wait + 30}]})
    if not hooks:
        settings.pop("hooks", None)
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    print(("Removed" if "--remove" in sys.argv else "Installed") + f" Tether hooks in {SETTINGS}")
    print("Restart open Claude Code sessions (or run /hooks) so they pick up the change.")


if __name__ == "__main__":
    main()
