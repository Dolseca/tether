"""The PC tools Nova's AI can use, served to it over MCP (see mcp.py)."""
import asyncio
import base64
import difflib
import json
import os
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path

import apps
import assistant as A
import control
import gpu
import learn
import system


def _txt(s) -> list:
    return [{"type": "text", "text": s if isinstance(s, str) else json.dumps(s, ensure_ascii=False)}]


def tool_specs() -> list:
    S = lambda props=None, req=None: {"type": "object", "properties": props or {}, "required": req or []}
    s = lambda d: {"type": "string", "description": d}
    i = lambda d: {"type": "integer", "description": d}
    arr = lambda d: {"type": "array", "items": {"type": "string"}, "description": d}
    return [
        {"name": "get_pc_status", "description": "CPU, memory, disk, battery, uptime and the biggest running apps.", "inputSchema": S()},
        {"name": "get_active_window", "description": "The app and window title the user has in front right now.", "inputSchema": S()},
        {"name": "screenshot", "description": "See what's on the PC screen right now.", "inputSchema": S()},
        {"name": "set_volume", "description": "Set the PC volume to a level 0-100.", "inputSchema": S({"level": i("0-100")}, ["level"])},
        {"name": "media", "description": "Media keys for whatever is playing (Spotify, YouTube, ...).", "inputSchema": S({"action": {"type": "string", "enum": ["play_pause", "next", "previous", "stop", "mute"]}}, ["action"])},
        {"name": "open_app", "description": "Open any app or game by name: Start menu apps, Steam and Epic games, and games/programs in folders on every drive (cracked, portable or copied games too). Understands nicknames and initials like 'rdr2', 'gta 5', 'ets2'. If it isn't found, use search_drives next.", "inputSchema": S({"name": s("App or game name or nickname, e.g. 'Spotify', 'rdr2'"), "drive": s("Optional: only look on this drive, by letter or label, e.g. 'E' or 'crack games'")}, ["name"])},
        {"name": "list_apps", "description": "List the apps and games Nova knows (Start menu, Steam, Epic, game folders on all drives) whose names contain a word. kind tells where each comes from.", "inputSchema": S({"query": s("Word to filter by, or empty for all"), "rescan": {"type": "boolean", "description": "Rescan every drive first (after installing something new)"}})},
        {"name": "list_drives", "description": "The PC's drives with their letters, names (labels like 'CRACK GAMES'), size and free space. Use it when the user names a drive.", "inputSchema": S()},
        {"name": "search_drives", "description": "Search whole drives (or one folder) for folders, programs or files by name. Finds games and programs anywhere, also by initials ('rdr2'). For a game folder it also returns game_exe, the program that starts it. Takes 1-15 seconds.", "inputSchema": S({"query": s("Words in the name, e.g. 'red dead' or 'rdr2'"), "drive": s("Optional: drive letter or label ('E', 'crack games') or a folder path; empty = every drive"), "kind": {"type": "string", "enum": ["any", "folder", "program"], "description": "default any"}}, ["query"])},
        {"name": "launch_program", "description": "Start a program (.exe) or shortcut (.lnk/.url) by its full path, e.g. a game_exe from search_drives, from its own folder. Give the app's name so next time open_app finds it instantly. Scripts are refused.", "inputSchema": S({"path": s("Full path to the .exe/.lnk/.url"), "name": s("What the user calls it, e.g. 'Red Dead Redemption 2'")}, ["path"])},
        {"name": "close_app", "description": "Close (end) a running app by name. Ask the user first.", "inputSchema": S({"name": s("App/process name, e.g. 'spotify'")}, ["name"])},
        {"name": "open_website", "description": "Open a web page in the PC's browser.", "inputSchema": S({"url": s("Full http(s) URL")}, ["url"])},
        {"name": "find_files", "description": "Find the user's own files by name (Desktop, Documents, Downloads, Pictures, Videos, Music, OneDrive and Claude projects). Newest first. For other drives, games or programs use search_drives.", "inputSchema": S({"query": s("Words in the file name, e.g. 'invoice march' or '.blend'")}, ["query"])},
        {"name": "open_file", "description": "Open a file or folder anywhere (a path from find_files or search_drives) with its default app; folders open in File Explorer. For programs use launch_program.", "inputSchema": S({"path": s("Full path")}, ["path"])},
        {"name": "type_text", "description": "Type text into the focused window on the PC.", "inputSchema": S({"text": s("Text to type"), "press_enter": {"type": "boolean"}}, ["text"])},
        {"name": "press_keys", "description": "Press a key or shortcut, e.g. 'ctrl+s', 'alt+tab', 'win+d', 'f5', 'enter'.", "inputSchema": S({"combo": s("Key combo")}, ["combo"])},
        {"name": "get_clipboard", "description": "Read the PC clipboard (text).", "inputSchema": S()},
        {"name": "clipboard_history", "description": "Recent things copied on the PC or phone (newest first).", "inputSchema": S({"limit": i("How many, default 10")})},
        {"name": "set_clipboard", "description": "Put text on the PC clipboard (it also syncs to the phone).", "inputSchema": S({"text": s("Text")}, ["text"])},
        {"name": "send_to_phone", "description": "Send a link, code or longer text to the user's phone (notification + clipboard list).", "inputSchema": S({"text": s("What to send"), "title": s("Short title")}, ["text"])},
        {"name": "send_screenshot_to_phone", "description": "Take a screenshot of the PC and send the picture to the phone.", "inputSchema": S()},
        {"name": "find_my_phone", "description": "Make the user's phone ring loudly.", "inputSchema": S()},
        {"name": "set_reminder", "description": "Remind the user later (spoken + phone notification). Give minutes_from_now OR at (24h HH:MM, today or tomorrow). repeat: '' (once), 'daily' or 'weekdays'.", "inputSchema": S({"text": s("What to remind about"), "minutes_from_now": {"type": "number"}, "at": s("HH:MM 24h local time"), "repeat": {"type": "string", "enum": ["", "daily", "weekdays"]}}, ["text"])},
        {"name": "list_reminders", "description": "Upcoming reminders and timers.", "inputSchema": S()},
        {"name": "cancel_reminder", "description": "Cancel a reminder by id.", "inputSchema": S({"id": s("Reminder id")}, ["id"])},
        {"name": "list_add", "description": "Add items to one of the user's lists (shopping, to-do, or any name; created if new).", "inputSchema": S({"list": s("List name"), "items": arr("Items to add")}, ["list", "items"])},
        {"name": "list_get", "description": "Read a list, or every list if 'list' is empty.", "inputSchema": S({"list": s("List name, optional")})},
        {"name": "list_remove", "description": "Remove items (matched by text) from a list, or clear it with clear=true.", "inputSchema": S({"list": s("List name"), "items": arr("Items to remove"), "clear": {"type": "boolean"}}, ["list"])},
        {"name": "list_routines", "description": "The user's routines with their steps and trigger phrases.", "inputSchema": S()},
        {"name": "run_routine", "description": "Run one of the user's routines by name (it runs in the background and reports back).", "inputSchema": S({"name": s("Routine name")}, ["name"])},
        {"name": "save_routine", "description": "Create or replace a routine. Steps are plain commands: 'volume 20', 'open spotify', 'pause', 'lock', 'say <text>', 'wait <seconds>', 'remind me in 50 minutes to stretch', or any question for you.", "inputSchema": S({"name": s("Routine name, e.g. 'Movie night'"), "steps": arr("Commands in order"), "triggers": arr("Extra phrases that start it, e.g. 'movie time'"), "at": s("Optional: start it by itself at this time, HH:MM 24h"), "days": {"type": "string", "enum": ["daily", "weekdays", "weekends"], "description": "With at"}, "app": s("Optional: start it by itself when this app or game opens, e.g. 'RDR2' or 'Discord'")}, ["name", "steps"])},
        {"name": "delete_routine", "description": "Delete a routine by name. Ask the user first.", "inputSchema": S({"name": s("Routine name")}, ["name"])},
        {"name": "remember", "description": "Save a lasting fact about the user (preferences, names, projects).", "inputSchema": S({"fact": s("One short fact")}, ["fact"])},
        {"name": "forget", "description": "Delete remembered facts containing this text.", "inputSchema": S({"text": s("Text to match")}, ["text"])},
        {"name": "get_weather", "description": "Current weather and today's forecast. Empty place = where the PC is.", "inputSchema": S({"place": s("City, optional")})},
        {"name": "claude_code_activity", "description": "Recent Claude Code activity on the PC: finished tasks, requests waiting for approval, background tasks and their results.", "inputSchema": S()},
        {"name": "start_claude_task", "description": "Start Claude Code on a coding task in one of the user's projects, in the background. Confirm the task with the user first. mode: 'plan' (only plans, changes nothing), 'acceptEdits' (may edit files; shell commands are refused), 'manual' (asks permission, approvals go to the phone in Away mode).", "inputSchema": S({"project": s("Project folder name"), "task": s("Clear instructions for Claude Code"), "mode": {"type": "string", "enum": ["plan", "acceptEdits", "manual"]}}, ["project", "task"])},
        {"name": "power", "description": "lock, screen_off, sleep, shutdown, restart or cancel (a pending shutdown). Ask before shutdown/restart/sleep.", "inputSchema": S({"action": {"type": "string", "enum": ["lock", "screen_off", "sleep", "shutdown", "restart", "cancel"]}}, ["action"])},
        {"name": "sound", "description": "PC speakers and microphone: read the volume, set it exactly, step it, mute/unmute the speakers or the mic.", "inputSchema": S({"action": {"type": "string", "enum": ["get", "set", "up", "down", "mute", "unmute", "mic_mute", "mic_unmute"]}, "level": i("0-100, for set"), "step": i("How much for up/down, default 10")}, ["action"])},
        {"name": "display", "description": "Screen brightness (built-in/laptop screens only) and Windows dark/light mode.", "inputSchema": S({"brightness": i("0-100, optional"), "dark_mode": {"type": "boolean", "description": "true = dark, false = light; optional"}})},
        {"name": "list_windows", "description": "The app windows open on the PC (front first), with ids for control_window.", "inputSchema": S()},
        {"name": "control_window", "description": "Focus (switch to), minimize, maximize, restore, close (the app may ask to save) or snap a window left/right. Target by app or title words ('discord', 'chrome', 'notepad') or an id from list_windows; 'active' = the window in front. Use show_desktop to minimize everything.", "inputSchema": S({"window": s("App/title words, an id, or 'active'"), "action": {"type": "string", "enum": list(system.ACTIONS) + ["show_desktop"]}}, ["action"])},
        {"name": "open_settings", "description": "Open a Windows Settings page by plain name: display, sound, bluetooth, wifi, network, night light, notifications, power, battery, storage, apps, default apps, startup apps, update, background, colors, taskbar, mouse, keyboard, printers, microphone, privacy, time, language, gaming... Empty = Settings home.", "inputSchema": S({"page": s("Page name")})},
        {"name": "network_info", "description": "The PC's local IP, Wi-Fi name and signal, network adapters and whether the internet works.", "inputSchema": S()},
        {"name": "learn_fix", "description": "Speech recognition misheard something and you worked out what the user meant (e.g. heard 'our dr2', meant 'RDR2'; heard 'نوفة' meant 'نوفا'): save it so it's heard right from now on. Use the exact misheard words.", "inputSchema": S({"heard": s("The words as they were transcribed"), "meant": s("What the user actually said")}, ["heard", "meant"])},
        {"name": "learn_word", "description": "Teach speech recognition a name or word the user uses (a friend's name, a game, a place), so it's heard correctly.", "inputSchema": S({"word": s("The word or name, spelled right")}, ["word"])},
        {"name": "phone_status", "description": "The user's phone: battery, charging, ringer mode, Do Not Disturb, and whether its link to the PC is on.", "inputSchema": S()},
        {"name": "phone_notifications", "description": "Recent notifications on the user's phone (messages, calls, apps), newest first. Filter by person/words or app. Each has a key for reply_on_phone.", "inputSchema": S({"who": s("Optional: a name or words to find"), "app": s("Optional: app, e.g. 'whatsapp'"), "limit": i("Default 10")})},
        {"name": "reply_on_phone", "description": "Reply to a message notification on the phone (WhatsApp, Telegram, SMS... any that has a reply button), sent from the phone. Give the key from phone_notifications, or who to find the latest message from them. Confirm the text with the user first unless they dictated it exactly.", "inputSchema": S({"key": s("Notification key"), "who": s("Or: the person's name"), "text": s("The reply")}, ["text"])},
        {"name": "phone_call", "description": "The call ringing on the phone: decline it, or answer it (the user then talks on the phone).", "inputSchema": S({"action": {"type": "string", "enum": ["decline", "answer"]}}, ["action"])},
        {"name": "pc_activity", "description": "What the user did on the PC: active time, the apps and games they used and for how long (today, yesterday or the last 7 days), and the game being played now.", "inputSchema": S({"when": {"type": "string", "enum": ["today", "yesterday", "week"]}})},
        {"name": "gpu_status", "description": "The NVIDIA graphics card's load, temperature and video memory.", "inputSchema": S()},
        {"name": "game_capture", "description": "Xbox Game Bar: clip the last 30 seconds, start/stop recording, or an in-game screenshot.", "inputSchema": S({"action": {"type": "string", "enum": ["clip", "record_toggle", "screenshot"]}}, ["action"])},
        {"name": "phone_control", "description": "Control the phone: ringer normal/vibrate/silent, Do Not Disturb on/off, open a link on the phone, dismiss a notification by key, or ring it loudly to find it.", "inputSchema": S({"action": {"type": "string", "enum": ["ringer_normal", "ringer_vibrate", "ringer_silent", "dnd_on", "dnd_off", "open_link", "dismiss", "ring"]}, "url": s("For open_link"), "key": s("For dismiss")}, ["action"])},
        {"name": "run_quick_action", "description": "Run one of the user's configured quick actions by name.", "inputSchema": S({"name": s("Action name")}, ["name"])},
    ]


def _roots(ctx) -> list:
    return control.search_roots(ctx.cfg["claude_projects"])


async def call_tool(ctx, name: str, a: dict) -> tuple:
    """Returns (content_blocks, is_error)."""
    nova = ctx.nova
    try:
        if name == "get_pc_status":
            st = await asyncio.to_thread(control.stats)
            st["top_apps"] = [{"name": p["name"], "mem_mb": round(p["mem"] / 1e6)} for p in await asyncio.to_thread(control.processes, 6)]
            return _txt(st), False
        if name == "get_active_window":
            return _txt(control.active_window()), False
        if name == "screenshot":
            jpg = await asyncio.to_thread(control.screenshot_jpeg, 1400, 60)
            return [{"type": "image", "data": base64.b64encode(jpg).decode(), "mimeType": "image/jpeg"}], False
        if name == "set_volume":
            return _txt(f"Volume set to {control.set_volume(int(a['level']))}%"), False
        if name == "media":
            key = {"play_pause": "playpause", "next": "next", "previous": "prev", "stop": "stop", "mute": "mute"}[a["action"]]
            control.press(key)
            return _txt("ok"), False
        if name == "open_app":
            app = await asyncio.to_thread(control.find_app, a["name"], a.get("drive") or "")
            if not app:
                near = await asyncio.to_thread(apps.find, a["name"], a.get("drive") or "", 5)
                near = [x["name"] for sc, x in near if sc >= 0.45]
                return _txt(f"Nothing in the app and game index matches '{a['name']}'"
                            + (f" (closest: {', '.join(near)})" if near else "")
                            + ". Next: search_drives for it (every drive, or the drive the user named), then launch_program."), True
            await asyncio.to_thread(control.launch_app, app)
            where = {"steam": " through Steam", "epic": " through Epic"}.get(app["kind"], "")
            return _txt(f"Started {app['name']}{where}" + (f" ({app['exe']})" if app.get("exe") and app["kind"] in ("exe", "learned") else "")), False
        if name == "list_apps":
            if a.get("rescan"):
                await asyncio.to_thread(apps.rebuild)
            q = (a.get("query") or "").lower()
            found = [f"{x['name']} [{x['kind']}]" for x in await asyncio.to_thread(apps.all_apps)
                     if q in x["name"].lower() or q in apps.norm(x["name"])]
            return _txt(found[:200] or "None match."), False
        if name == "list_drives":
            return _txt(await asyncio.to_thread(apps.drives)), False
        if name == "search_drives":
            where = (a.get("drive") or "").strip()
            root = ""
            if where:
                root = where if (len(where) > 3 and os.path.isdir(where)) else await asyncio.to_thread(apps.drive_root, where)
                if not root:
                    return _txt(f"No drive or folder called '{where}'. Drives: " + json.dumps(await asyncio.to_thread(apps.drives))), True
            res = await asyncio.to_thread(apps.search, a["query"], root, a.get("kind") or "any")
            if not res["results"]:
                res["hint"] = "Nothing found. Try fewer or different words (the folder may use the full title or initials), or another drive."
            return _txt(res), False
        if name == "launch_program":
            path = await asyncio.to_thread(apps.launch_path, a["path"])
            if path.lower().endswith(".exe"):
                await asyncio.to_thread(apps.learn, path, a.get("name") or "")
            return _txt(f"Started {path}"), False
        if name == "close_app":
            ended = await asyncio.to_thread(control.close_app, a["name"])
            return _txt(f"Ended: {', '.join(ended)}" if ended else "Nothing matching was running."), not ended
        if name == "open_website":
            control.open_url(a["url"])
            return _txt("Opened"), False
        if name == "find_files":
            found = await asyncio.to_thread(control.find_files, a["query"], _roots(ctx))
            return _txt([{"path": f["path"], "modified": datetime.fromtimestamp(f["modified"]).strftime("%Y-%m-%d %H:%M"),
                          "size_kb": round(f["size"] / 1024)} for f in found] or "No files found with that name."), False
        if name == "open_file":
            control.open_file(a["path"], _roots(ctx))
            return _txt("Opened"), False
        if name == "type_text":
            control.type_text(a["text"][:5000])
            if a.get("press_enter"):
                control.press("enter")
            return _txt("Typed"), False
        if name == "press_keys":
            control.press(a["combo"])
            return _txt("Pressed"), False
        if name == "get_clipboard":
            import clipboard_win as clip
            kind, val = await asyncio.to_thread(clip.read)
            return _txt(val[:20000] if kind == "text" else f"(clipboard holds {kind or 'nothing'})"), False
        if name == "clipboard_history":
            n = max(1, min(int(a.get("limit") or 10), 40))
            return _txt([{"from": c["source"], "when": datetime.fromtimestamp(c["ts"]).strftime("%H:%M"),
                          "kind": c["kind"], "text": c.get("text", "")[:500]} for c in ctx.clips[:n]]), False
        if name == "set_clipboard":
            import clipboard_win as clip
            await asyncio.to_thread(clip.write_text, a["text"])
            return _txt("Copied"), False
        if name == "send_to_phone":
            await ctx.add_clip({"kind": "text", "text": a["text"][:100_000], "source": "pc", "hash": secrets.token_hex(8)})
            await ctx.push(a.get("title") or ctx.cfg["assistant"]["name"], a["text"][:400], tags=["incoming_envelope"],
                           click=ctx.base_url() + "/#sync")
            return _txt("Sent to the phone"), False
        if name == "send_screenshot_to_phone":
            await nova.screenshot_to_phone()
            return _txt("Sent"), False
        if name == "find_my_phone":
            await nova.ring_phone()
            return _txt("The phone is ringing"), False
        if name == "set_reminder":
            if a.get("minutes_from_now") is not None:
                due = time.time() + float(a["minutes_from_now"]) * 60
            elif a.get("at"):
                hh, mm = (int(x) for x in a["at"].split(":")[:2])
                dt = datetime.now().replace(hour=hh, minute=mm, second=0, microsecond=0)
                if dt <= datetime.now():
                    dt += timedelta(days=1)
                due = dt.timestamp()
            else:
                return _txt("Give minutes_from_now or at"), True
            rep = a.get("repeat") if a.get("repeat") in ("daily", "weekdays") else ""
            r = await nova.add_reminder(a["text"], due, rep)
            return _txt(f"Reminder {r['id']} set for {r['when_spoken']}{' (' + rep + ')' if rep else ''}"), False
        if name == "list_reminders":
            return _txt([{"id": r["id"], "text": r["text"], "when": r["when_spoken"], "repeat": r.get("repeat", ""),
                          "date": datetime.fromtimestamp(r["due"]).strftime("%a %d %b")} for r in nova.reminders] or "none"), False
        if name == "cancel_reminder":
            ok = await nova.cancel_reminder(a["id"])
            return _txt("Cancelled" if ok else "No such reminder"), not ok
        if name == "list_add":
            ln = A.list_name(a["list"])
            lists = A.load_lists()
            cur = lists.setdefault(ln, [])
            cur.extend(x.strip() for x in a["items"] if x.strip() and x.strip() not in cur)
            A.save_lists(lists)
            await ctx.broadcast({"type": "lists", "lists": A.load_lists()})
            return _txt(f"{ln} list now: {cur}"), False
        if name == "list_get":
            lists = A.load_lists()
            if a.get("list"):
                return _txt(lists.get(A.list_name(a["list"]), []) or "That list is empty."), False
            return _txt(lists or "No lists yet."), False
        if name == "list_remove":
            ln = A.list_name(a["list"])
            lists = A.load_lists()
            before = lists.get(ln, [])
            if a.get("clear"):
                lists.pop(ln, None)
            else:
                drop = [x.lower() for x in a.get("items") or []]
                lists[ln] = [x for x in before if not any(d in x.lower() for d in drop)]
            A.save_lists(lists)
            await ctx.broadcast({"type": "lists", "lists": A.load_lists()})
            return _txt(f"{ln} list now: {lists.get(ln, [])}"), False
        if name == "list_routines":
            return _txt(A.load_routines()), False
        if name == "run_routine":
            r = A.find_routine(a["name"]) or _closest_routine(a["name"])
            if not r:
                return _txt("No such routine. Available: " + ", ".join(x["name"] for x in A.load_routines())), True
            asyncio.create_task(nova.run_routine_background(r))
            return _txt(f"Started {r['name']}; it reports back by itself, so just confirm briefly."), False
        if name == "save_routine":
            routines = [r for r in A.load_routines() if r["name"].lower() != a["name"].strip().lower()]
            new = A.clean_routine({"name": a["name"], "steps": a["steps"], "triggers": a.get("triggers") or [],
                                   "at": a.get("at", ""), "days": a.get("days", "daily"), "app": a.get("app", "")})
            routines.append(new)
            A.save_routines(routines)
            await ctx.broadcast({"type": "routines", "routines": A.load_routines()})
            return _txt(f"Saved {new['name']}"), False
        if name == "delete_routine":
            routines = A.load_routines()
            keep = [r for r in routines if r["name"].lower() != a["name"].strip().lower()]
            A.save_routines(keep)
            await ctx.broadcast({"type": "routines", "routines": keep})
            return _txt("Deleted" if len(keep) < len(routines) else "No such routine"), len(keep) == len(routines)
        if name == "remember":
            facts = A.remember_fact(a["fact"])
            await ctx.broadcast({"type": "memory", "memory": facts})
            return _txt("Saved"), False
        if name == "forget":
            facts = A.load_memory()
            keep = [f for f in facts if a["text"].lower() not in f.lower()]
            A.save_memory(keep)
            await ctx.broadcast({"type": "memory", "memory": keep})
            return _txt(f"Forgot {len(facts) - len(keep)} fact(s)"), False
        if name == "get_weather":
            return _txt(await A.weather(a.get("place") or ctx.cfg["assistant"].get("location", ""))), False
        if name == "claude_code_activity":
            b = ctx.bridge
            return _txt({
                "recent_events": [{"when": datetime.fromtimestamp(e["ts"]).strftime("%H:%M"), "title": e["title"], "message": e.get("message", "")[:200]} for e in b.events[:10]],
                "waiting_for_approval": [p.info["detail"] for p in b.pending.values()],
                "background_tasks": [{**r.summary(), "last_output": next((e["text"][:600] for e in reversed(r.events) if e["kind"] in ("result", "text")), "")}
                                     for r in list(b.runs.values())[-5:]],
            }), False
        if name == "start_claude_task":
            projects = ctx.cfg["claude_projects"]
            if not projects:
                return _txt("No Claude projects are set up. The user adds them in Tether's Settings > Claude projects."), True
            names = {Path(p).name.lower(): p for p in projects}
            want = a["project"].strip().lower()
            hit = names.get(want) or next((p for n, p in names.items() if want in n), None)
            if not hit:
                close = difflib.get_close_matches(want, list(names), 1, 0.5)
                hit = names[close[0]] if close else None
            if not hit:
                return _txt("No project by that name. Projects: " + ", ".join(Path(p).name for p in projects)), True
            mode = a.get("mode") if a.get("mode") in ("plan", "acceptEdits", "manual") else "acceptEdits"
            run = await ctx.bridge.start_run(a["task"], hit, mode)
            return _txt(f"Started in {Path(hit).name} ({mode}), run id {run.id}. You'll announce the result when it finishes."), False
        if name == "sound":
            act = a["action"]
            if act == "get":
                return _txt({**await asyncio.to_thread(system.volume), "mic_muted": await asyncio.to_thread(system.mic_muted)}), False
            if act == "set":
                return _txt(f"Volume {await asyncio.to_thread(system.set_volume, int(a.get('level', 50)))}%"), False
            if act in ("up", "down"):
                st = abs(int(a.get("step") or 10))
                return _txt(f"Volume {await asyncio.to_thread(system.change_volume, st if act == 'up' else -st)}%"), False
            if act in ("mute", "unmute"):
                return _txt("Speakers muted" if await asyncio.to_thread(system.set_speaker_mute, act == "mute") else "Speakers on"), False
            on = await asyncio.to_thread(system.set_mic_mute, act == "mic_mute")
            return _txt("Mic muted" if on else "Mic on"), False
        if name == "display":
            out = []
            if a.get("dark_mode") is not None:
                out.append("Dark mode on" if await asyncio.to_thread(system.set_dark_mode, bool(a["dark_mode"])) else "Light mode on")
            if a.get("brightness") is not None:
                out.append(f"Brightness {await asyncio.to_thread(system.set_brightness, int(a['brightness']))}%")
            if not out:
                b = await asyncio.to_thread(system.brightness)
                out.append(f"Brightness {b}%" if b is not None else "Brightness can't be read on this screen")
                out.append("dark mode" if system.dark_mode() else "light mode")
            return _txt(", ".join(out)), False
        if name == "list_windows":
            return _txt(await asyncio.to_thread(system.windows)), False
        if name == "control_window":
            if a["action"] == "show_desktop":
                await asyncio.to_thread(system.show_desktop)
                return _txt("Showing the desktop"), False
            target = (a.get("window") or "active").strip()
            if target.lower() in ("active", "this", "current", ""):
                target = next((w["id"] for w in await asyncio.to_thread(system.windows) if w["active"]), None)
                if target is None:
                    return _txt("No window is in front."), True
            w = await asyncio.to_thread(system.window_action, target, a["action"])
            return _txt(f"{a['action']} done: {w.get('app')} - {w.get('title')}"), False
        if name == "open_settings":
            return _txt(f"Opened ms-settings:{await asyncio.to_thread(system.open_settings, a.get('page') or '')}"), False
        if name == "network_info":
            return _txt(await asyncio.to_thread(system.network)), False
        if name == "learn_fix":
            return (_txt(f"Learned: '{a['heard']}' means '{a['meant']}'"), False) if learn.add_fix(a["heard"], a["meant"])                 else (_txt("Nothing to learn there (same words or too long)."), True)
        if name == "learn_word":
            learn.add_word(a["word"])
            return _txt(f"Learned the word {a['word']}"), False
        if name == "phone_status":
            ph = ctx.phone
            return _txt({"link_on": ph.online(), **ph.status} if ph.status else {"link_on": ph.online(), "note": "The phone link isn't on: the user turns it on in the Tether phone app (Settings > Phone link)."}), False
        if name == "phone_notifications":
            ph = ctx.phone
            if not ph.notifs:
                return _txt("No phone notifications" + ("" if ph.online() else " (the phone link isn't on: Tether phone app > Settings > Phone link)")), False
            items = ph.find(a.get("who") or "", a.get("app") or "")
            return _txt(ph.summary_of(items, int(a.get("limit") or 10))), False
        if name == "reply_on_phone":
            ph = ctx.phone
            key = a.get("key") or ""
            if not key:
                hits = ph.find(a.get("who") or "", "", need_reply=True)
                if not hits:
                    return _txt("No message from them with a reply button on the phone right now."), True
                key = hits[0]["key"]
            n = next((x for x in ph.notifs if x["key"] == key), None)
            if not n or not n["reply"]:
                return _txt("That notification can't be answered from here (no reply button)."), True
            await ph.send({"op": "reply", "key": key, "text": a["text"][:1000]})
            return _txt(f"Reply sent through the phone to {n['title']} ({n['app']})" + ("" if ph.online() else "; the phone link looks offline, it goes when the phone is back")), False
        if name == "phone_call":
            if not ctx.phone.call and not any(n.get("call") == "active" for n in ctx.phone.notifs):
                return _txt("No call is ringing right now."), True
            await ctx.phone.send({"op": "call", "action": a["action"]})
            return _txt("Declined" if a["action"] == "decline" else "Answered on the phone"), False
        if name == "pc_activity":
            w = a.get("when") or "today"
            data = ctx.activity.week() if w == "week" else ctx.activity.day(w)
            data["playing_now"] = ctx.activity.playing()
            data["minutes"] = {k: [[n, round(v / 60)] for n, v in data[k]] for k in ("apps", "games")}
            del data["apps"], data["games"]
            return _txt(data), False
        if name == "gpu_status":
            return _txt(gpu.stats() or "No NVIDIA graphics card found"), False
        if name == "game_capture":
            combo = {"clip": "win+alt+g", "record_toggle": "win+alt+r", "screenshot": "win+alt+printscreen"}[a["action"]]
            control.press(combo)
            return _txt("Done (saved to Videos > Captures; clips need background recording on in Windows Settings > Gaming > Captures)"), False
        if name == "phone_control":
            act = a["action"]
            cmd = {"ringer_normal": {"op": "ringer", "mode": "normal"}, "ringer_vibrate": {"op": "ringer", "mode": "vibrate"},
                   "ringer_silent": {"op": "ringer", "mode": "silent"}, "dnd_on": {"op": "dnd", "on": True},
                   "dnd_off": {"op": "dnd", "on": False}, "open_link": {"op": "open", "url": a.get("url", "")},
                   "dismiss": {"op": "dismiss", "key": a.get("key", "")}, "ring": {"op": "ring"}}[act]
            if act == "open_link" and not str(cmd["url"]).startswith(("http://", "https://")):
                return _txt("Give a full http(s) link."), True
            await ctx.phone.send(cmd)
            return _txt("Sent to the phone" + ("" if ctx.phone.online() else " (its link is offline right now; it goes when it's back)")), False
        if name == "power":
            if a["action"] in ("shutdown", "restart", "sleep") and not ctx.cfg["allow_power"]:
                return _txt("Power controls are turned off in Tether's settings."), True
            control.power(a["action"])
            return _txt({"shutdown": "Shutting down in 30 seconds (can be cancelled)", "restart": "Restarting in 30 seconds (can be cancelled)"}.get(a["action"], "Done")), False
        if name == "run_quick_action":
            for qa in ctx.cfg["quick_actions"]:
                if qa["name"].lower() == a["name"].lower():
                    control.run_quick_action(qa["command"])
                    return _txt(f"Ran {qa['name']}"), False
            return _txt("No such quick action. Available: " + ", ".join(q["name"] for q in ctx.cfg["quick_actions"])), True
        return _txt(f"Unknown tool {name}"), True
    except Exception as e:
        return _txt(f"Error: {e}"), True


def _closest_routine(name: str):
    routines = A.load_routines()
    names = [r["name"].lower() for r in routines]
    m = difflib.get_close_matches(name.lower(), names, 1, 0.6)
    return routines[names.index(m[0])] if m else None
