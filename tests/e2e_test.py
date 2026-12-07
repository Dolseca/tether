"""End-to-end test against a running Tether server.

  1. Start a test server with its own data folder and port, e.g. (PowerShell):
       $env:TETHER_DATA="$env:TEMP\\tether-test"
       $env:TETHER_MODELS="$env:LOCALAPPDATA\\Tether\\data\\whisper"; $env:TETHER_NO_DOWNLOAD="1"
       python pc\\server.py
     (TETHER_MODELS reuses the speech models the real app already has; TETHER_NO_DOWNLOAD stops a test folder
      from downloading hundreds of MB of models or the voice pack again - it fails loudly instead)
     (put this in that folder's config.json first:
      {"port": 8799, "ntfy": {"enabled": false},
       "assistant": {"hotkey": "ctrl+alt+shift+f11", "downloads_dir": "<that folder>\\dl"}} )
  2. python tests\\e2e_test.py            (add --ai to also test the Claude-powered replies)

It uses the real Windows clipboard and puts back what was on it afterwards.
"""
import asyncio
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
from PIL import Image, ImageGrab

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pc"))
import clipboard_win as clip  # noqa: E402

DATA = Path(os.environ.get("TETHER_DATA", Path(os.environ["TEMP"]) / "tether-test"))
CFG = json.loads((DATA / "config.json").read_text(encoding="utf-8"))
TOK = CFG["token"]
B = f"http://127.0.0.1:{CFG['port']}"
HOOK = str(ROOT / "hooks" / "tether_hook.py")
results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def hook(event, headless=False):
    env = dict(os.environ, TETHER_DATA=str(DATA))
    env.pop("TETHER_HEADLESS", None)
    if headless:
        env["TETHER_HEADLESS"] = "1"
    p = subprocess.Popen([sys.executable, HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    p.stdin.write(json.dumps(event).encode())
    p.stdin.close()
    return p


async def until(ws, type_, timeout=5, pred=lambda m: True):
    end = time.time() + timeout
    while time.time() < end:
        try:
            m = await asyncio.wait_for(ws.receive_json(), end - time.time())
        except asyncio.TimeoutError:
            break
        if m["type"] == type_ and pred(m):
            return m
    return None


async def main():
    saved_kind, saved = clip.read()
    try:
        async with aiohttp.ClientSession(headers={"X-Tether-Token": TOK}) as s:
            ws = await s.ws_connect(f"{B}/ws?t={TOK}")
            st = await ws.receive_json()
            check("websocket sends state", st["type"] == "state" and "nova" in st["state"])
            nv = st["state"]["nova"]
            check("state has lists, routines, personalities", {"lists", "routines", "personalities"} <= set(nv) and len(nv["routines"]) >= 4)
            check("global shortcut registered", nv["hotkey"]["ok"], nv["hotkey"])
            async with aiohttp.ClientSession() as anon:
                r = await anon.get(f"{B}/api/state")
                check("no token -> 401", r.status == 401)
                r = await anon.post(f"{B}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                check("MCP without token -> 401", r.status == 401)

            # ---------------- clipboard
            await s.post(f"{B}/api/clip", json={"text": "hello from phone https://x"})
            m = await until(ws, "clip")
            check("phone text broadcast", m and m["clip"]["source"] == "phone")
            await asyncio.sleep(1.2)
            check("PC clipboard has phone text", clip.read() == ("text", "hello from phone https://x"))
            check("no echo back", await until(ws, "clip", 1.0) is None)
            clip.write_text("https://example.com/page")
            m = await until(ws, "clip", 3)
            check("PC copy reaches phone + link detected", m and m["clip"]["source"] == "pc" and m["clip"]["is_link"])
            clip.write_image(Image.new("RGB", (40, 30), (200, 50, 50)))
            m = await until(ws, "clip", 3)
            ok = m and m["clip"]["kind"] == "image"
            check("PC image reaches phone", ok)
            if ok:
                r = await s.get(f"{B}/api/clip/{m['clip']['id']}/image")
                check("image download", Image.open(io.BytesIO(await r.read())).size == (40, 30))
            buf = io.BytesIO()
            Image.new("RGB", (64, 48), (20, 160, 90)).save(buf, "PNG")
            fd = aiohttp.FormData()
            fd.add_field("file", buf.getvalue(), filename="p.png", content_type="image/png")
            r = await s.post(f"{B}/api/clip", data=fd)
            await asyncio.sleep(0.6)
            g = ImageGrab.grabclipboard()
            check("phone image on PC clipboard", r.status == 200 and isinstance(g, Image.Image) and g.size == (64, 48))
            fd = aiohttp.FormData()
            fd.add_field("files", b"abc", filename="notes.txt")
            fd.add_field("files", b"abcd", filename="notes.txt")
            j = await (await s.post(f"{B}/api/files", data=fd)).json()
            check("files saved without overwriting", [f["name"] for f in j["saved"]] == ["notes.txt", "notes (1).txt"], j)

            # ---------------- Claude hooks
            hook({"hook_event_name": "Stop", "cwd": "F:/Games/demo", "session_id": "s1", "last_assistant_message": "All tests pass."}).wait(10)
            m = await until(ws, "claude_event")
            check("Stop hook -> phone", m and m["event"]["kind"] == "done")
            m = await until(ws, "nova_say", 3)
            check("Claude alert spoken by Nova", m and "finished" in m["text"])
            ev = {"hook_event_name": "PermissionRequest", "cwd": "F:/Games/demo", "session_id": "s2",
                  "tool_name": "Bash", "tool_input": {"command": "npm test"}}
            await s.post(f"{B}/api/away", json={"on": False})
            t0 = time.time()
            out = hook(ev).stdout.read()
            check("not away: normal prompt, instantly", out.strip() == b"" and time.time() - t0 < 5)
            await s.post(f"{B}/api/away", json={"on": True})
            for behavior in ("allow", "deny"):
                p = hook(ev)
                m = await until(ws, "claude_pending")
                check(f"pending reaches phone ({behavior})", m and m["pending"]["detail"] == "Bash: npm test")
                if behavior == "allow":
                    r = await s.post(f"{B}/decide/{m['pending']['id']}/wrongcode/allow")
                    check("wrong one-time code refused", r.status == 410)
                await s.post(f"{B}/api/claude/decide", json={"id": m["pending"]["id"], "behavior": behavior})
                d = json.loads(await asyncio.to_thread(p.stdout.read))
                check(f"hook prints {behavior}", d["hookSpecificOutput"]["decision"]["behavior"] == behavior)
            await s.post(f"{B}/api/away", json={"on": False})
            check("hook skips phone-started runs", hook(ev, headless=True).stdout.read() == b"")

            # ---------------- Nova (instant layer, no AI needed)
            async def nova(text):
                await s.post(f"{B}/api/nova", json={"text": text, "origin": "test"})
                m = await until(ws, "nova_msg", 120, lambda m: m["msg"]["role"] == "nova")
                return m["msg"] if m else {}
            r = await nova("Hey Nova, what time is it?")
            check("instant: time", r.get("fast") and r["text"].startswith("It's"))
            r = await nova("how's my pc doing")
            check("instant: PC status", r.get("fast") and "CPU" in r["text"])
            r = await nova("remind me in 2 seconds to stretch")
            check("instant: reminder set", r.get("fast") and "remind you" in r["text"])
            m = await until(ws, "nova_say", 8, lambda m: m.get("kind") == "reminder")
            check("reminder fires and is spoken", m and "stretch" in m["text"])
            r = await s.get(f"{B}/api/tts", params={"text": "Test."})
            check("neural voice streams mp3", r.status == 200 and r.headers.get("Content-Type") == "audio/mpeg" and len(await r.read()) > 1000)
            r = await s.get(f"{B}/api/tts", params={"text": "x", "voice": "not-a-voice"})
            check("unknown voice refused", r.status == 400)
            r = await s.post(f"{B}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
            check("MCP initialize", (await r.json())["result"]["serverInfo"]["name"] == "tether")
            r = await s.post(f"{B}/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_pc_status", "arguments": {}}})
            check("MCP tool call", "cpu" in (await r.json())["result"]["content"][0]["text"])
            if "--ai" in sys.argv:
                r = await nova("Remember that my favourite colour is teal.")
                check("AI: remember tool", not r.get("fast") and "Remembering that" in r.get("steps", []), r)
                r = await nova("What's my favourite colour? One word.")
                check("AI: recalls it", "teal" in r.get("text", "").lower(), r)

            # ---------------- v3: lists, timers, routines, alerts, tools
            r = await nova("add milk, eggs and bread to my shopping list")
            check("instant: add to list", r.get("fast") and "milk, eggs and bread" in r["text"], r)
            r = await nova("what's on my shopping list?")
            check("instant: read list", "3 items" in r.get("text", ""), r)
            r = await nova("cross off eggs from my shopping list")
            check("instant: remove from list", r.get("text") == "Removed eggs.", r)
            r = await nova("set a timer for 2 seconds")
            check("instant: timer", r.get("text") == "Timer set for 2 seconds.", r)
            m = await until(ws, "nova_say", 8, lambda m: "timer is done" in m["text"])
            check("timer fires and is spoken", m)
            r = await s.post(f"{B}/api/routines", json={"routines": [
                {"name": "Test routine", "triggers": ["run the test"], "steps": ["say Routine says hi.", "what time is it"]}]})
            check("routines saved", r.status == 200)
            await s.post(f"{B}/api/nova", json={"text": "run the test", "origin": "test"})
            m = await until(ws, "nova_chunk", 5)
            check("routine speaks its first line right away", m and m["text"] == "Routine says hi.", m)
            m = await until(ws, "nova_msg", 5, lambda m: m["msg"]["role"] == "nova")
            check("routine runs every step", m and m["msg"]["streamed"] and "It's" in m["msg"]["text"], m)
            check("empty routine refused", (await s.post(f"{B}/api/routines", json={"routines": [{"name": "x", "steps": []}]})).status == 400)
            dl = Path(CFG["assistant"]["downloads_dir"])
            dl.mkdir(parents=True, exist_ok=True)
            (dl / "big-file.zip").write_bytes(b"x" * 5000)
            m = await until(ws, "nova_say", 25, lambda m: m.get("kind") == "alert")
            check("finished download announced", m and "big-file" in m["text"], m)
            r = await s.post(f"{B}/api/nova/settings", json={"hotkey": "ctrl"})
            check("bad shortcut refused", r.status == 400)
            r = await s.post(f"{B}/api/nova/settings", json={"personality": "butler", "briefing_time": "07:30"})
            check("personality + briefing time saved", r.status == 200)
            r = await s.post(f"{B}/api/nova/settings", json={"briefing_time": "25:99"})
            check("bad briefing time refused", r.status == 400)
            proj = DATA / "proj"
            proj.mkdir(exist_ok=True)
            (proj / "e2e_marker_notes.txt").write_text("hi")
            (proj / "evil.bat").write_text("echo hi")
            await s.post(f"{B}/api/settings", json={"claude_projects": [str(proj)]})

            async def tool(name, args):
                r = await s.post(f"{B}/mcp", json={"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": args}})
                res = (await r.json())["result"]
                return res["content"][0].get("text", ""), res.get("isError")
            txt, _ = await tool("find_files", {"query": "e2e_marker"})
            check("tool: find files", "e2e_marker_notes.txt" in txt, txt)
            txt, err = await tool("open_file", {"path": str(proj / "evil.bat")})
            check("tool: refuses to open scripts", err and "programs" in txt, txt)
            txt, err = await tool("open_file", {"path": "C:/Windows/notepad.exe"})
            check("tool: open_file refuses programs (launch_program starts them)", err, txt)
            txt, _ = await tool("get_active_window", {})
            check("tool: active window", '"app"' in txt, txt)
            txt, _ = await tool("list_add", {"list": "to do", "items": ["ship v3"]})
            m = await until(ws, "lists", 3)
            check("tool: list add syncs", m and "ship v3" in m["lists"].get("to-do", []), m)
            txt, _ = await tool("save_routine", {"name": "Movie night", "steps": ["volume 50", "say Enjoy"], "triggers": ["movie time"]})
            m = await until(ws, "routines", 3)
            check("tool: save routine", m and any(x["name"] == "Movie night" for x in m["routines"]), m)
            check("weather endpoint", (await s.get(f"{B}/api/weather")).status in (200, 503))
            if "--ai" in sys.argv:
                await s.post(f"{B}/api/nova", json={"text": "In two short sentences, what is a rainbow?", "origin": "test"})
                chunks, msg = [], None
                end = time.time() + 120
                while time.time() < end and not msg:
                    m = await asyncio.wait_for(ws.receive_json(), end - time.time())
                    if m["type"] == "nova_chunk":
                        chunks.append(m["text"])
                    elif m["type"] == "nova_msg" and m["msg"]["role"] == "nova":
                        msg = m["msg"]
                check("AI: reply streams as spoken chunks", chunks and msg and msg["streamed"], (chunks, msg))
                r = await nova("Explain briefly why the sky is blue.")
                check("AI: auto brain thinks harder for explanations", r.get("model") == "sonnet", r)

            # ---------------- guards
            for path in ("/api/stats", "/api/processes", "/api/pair.png", "/api/screen.jpg?w=400"):
                check("GET " + path, (await s.get(B + path)).status == 200)
            check("non-http link refused", (await s.post(f"{B}/api/open_url", json={"url": "file:///C:/Windows"})).status == 400)
            check("protected process refused", (await s.post(f"{B}/api/kill", json={"name": "explorer.exe"})).status == 400)
            check("run outside projects refused", (await s.post(f"{B}/api/claude/run", json={"prompt": "hi", "cwd": "C:/Windows", "mode": "manual"})).status == 400)
            await ws.close()
    finally:
        if saved_kind == "image":
            clip.write_image(saved)
        elif saved_kind == "text":
            clip.write_text(saved)
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


asyncio.run(main())
