"""Phone push notifications through ntfy (free, open source: https://ntfy.sh).

These reach the phone even when the Tether page is closed and the phone is
away from home. Only short texts go through ntfy, never the pairing token.
"""
import aiohttp


async def send(cfg: dict, title: str, message: str, *, tags=None, priority: int = 3,
               click: str = "", actions=None) -> bool:
    n = cfg.get("ntfy") or {}
    if not n.get("enabled") or not n.get("topic"):
        return False
    body = {
        "topic": n["topic"],
        "title": title[:120],
        "message": (message or " ")[:2000],
        "priority": priority,
        "tags": tags or [],
    }
    if click:
        body["click"] = click
    if actions:
        body["actions"] = actions
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(n.get("server", "https://ntfy.sh").rstrip("/"), json=body) as r:
                return r.status < 300
    except Exception as e:  # offline, ntfy down: never break the app for this
        print(f"[push] ntfy failed: {e}")
        return False
