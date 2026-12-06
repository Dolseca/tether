"""Claude Code hook -> Tether.

Registered in ~/.claude/settings.json by hooks/install_hooks.py for:
  Stop               -> "Claude finished"
  Notification       -> "Claude needs your permission / is waiting / has a question"
  PermissionRequest  -> while Away mode is on, waits for Allow / Deny from the phone

Uses only the standard library. Never blocks Claude for long and never fails it:
if Tether is not running, it exits quietly (and Claude asks as normal).
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

def _data_dir() -> Path:
    if os.environ.get("TETHER_DATA"):
        return Path(os.environ["TETHER_DATA"])
    beside = Path(__file__).resolve().parent.parent / "pc" / "data"     # running from a download / git clone
    if (beside / "config.json").exists():
        return beside
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Tether" / "data"  # the Windows app


DATA = _data_dir()


def main() -> None:
    if os.environ.get("TETHER_HEADLESS"):  # runs started from the phone report on their own
        return
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        event = json.load(sys.stdin)
        cfg = json.loads((DATA / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return
    name = event.get("hook_event_name", "")
    is_perm = name == "PermissionRequest"
    path = "/api/claude/permission" if is_perm else "/api/claude/hook"
    timeout = float(cfg.get("claude_approval_timeout", 300)) + 15 if is_perm else 5
    req = urllib.request.Request(
        f"http://127.0.0.1:{cfg.get('port', 8765)}{path}",
        data=json.dumps(event).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Tether-Token": cfg.get("token", "")},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            reply = json.loads(r.read().decode("utf-8") or "{}")
    except Exception:
        return  # Tether not running: Claude carries on as normal
    if is_perm and reply.get("behavior") in ("allow", "deny"):
        decision = {"behavior": reply["behavior"]}
        if reply["behavior"] == "deny":
            decision["message"] = reply.get("message", "Denied from phone.")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


if __name__ == "__main__":
    main()
