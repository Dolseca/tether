"""Claude Code bridge.

* Hook events (finished / needs you) from hooks/tether_hook.py.
* Permission requests answered from the phone while Away mode is on.
* "Ask Claude": runs `claude -p` on this PC and streams the output to the phone.
"""
import asyncio
import json
import os
import secrets
import shutil
import time
from pathlib import Path

RUN_MODES = ("manual", "plan", "acceptEdits", "auto")


def _project(cwd: str) -> str:
    return Path(cwd).name if cwd else ""


def _short(text: str, n: int = 300) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def describe_tool(name: str, tool_input: dict) -> str:
    """One readable line for a tool call, e.g. 'Bash: npm test'."""
    ti = tool_input or {}
    for key in ("command", "file_path", "path", "url", "pattern", "query", "description", "prompt"):
        if ti.get(key):
            return f"{name}: {_short(str(ti[key]), 240)}"
    return name


class Pending:
    def __init__(self, info: dict):
        self.id = secrets.token_hex(6)
        self.nonce = secrets.token_urlsafe(16)  # one-time code for ntfy buttons
        self.info = info
        self.future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.created = time.time()

    def public(self) -> dict:
        return {"id": self.id, "ts": self.created, **self.info}


class Run:
    def __init__(self, prompt: str, cwd: str, mode: str, resume: str = ""):
        self.id = secrets.token_hex(5)
        self.prompt = prompt
        self.cwd = cwd
        self.mode = mode
        self.resume = resume
        self.session_id = resume
        self.status = "starting"
        self.events: list = []
        self.cost = None
        self.started = time.time()
        self.proc = None

    def summary(self) -> dict:
        return {"id": self.id, "prompt": _short(self.prompt, 160), "cwd": self.cwd,
                "project": _project(self.cwd), "mode": self.mode, "status": self.status,
                "session_id": self.session_id, "cost": self.cost, "started": self.started}


class ClaudeBridge:
    def __init__(self, app_ctx):
        self.ctx = app_ctx  # gives .cfg, .broadcast(), .push(), .base_url(), .save_state()
        self.events: list = []
        self.pending: dict = {}
        self.runs: dict = {}
        self.recent_permission: dict = {}  # session_id -> time of last remote request

    # --------------------------------------------------------------- events
    def _add_event(self, ev: dict) -> dict:
        ev = {"id": secrets.token_hex(5), "ts": time.time(), **ev}
        self.events.insert(0, ev)
        del self.events[100:]
        self.ctx.save_state()
        return ev

    async def hook_event(self, data: dict) -> dict:
        name = data.get("hook_event_name", "")
        cwd = data.get("cwd", "")
        project = _project(cwd)
        sid = data.get("session_id", "")
        if name == "Stop":
            ev = self._add_event({"kind": "done", "title": f"Claude finished{' · ' + project if project else ''}",
                                  "message": _short(data.get("last_assistant_message", ""), 400),
                                  "cwd": cwd, "session_id": sid})
            prio, tags = 3, ["white_check_mark"]
        elif name == "Notification":
            ntype = data.get("notification_type", "")
            if ntype == "permission_prompt":
                if time.time() - self.recent_permission.get(sid, 0) < 30:
                    return {"ok": True, "skipped": "already asked on phone"}
                title, tags, prio = "Claude needs your permission", ["warning"], 4
            elif ntype == "idle_prompt":
                title, tags, prio = "Claude is waiting for you", ["hourglass"], 3
            elif ntype in ("elicitation_dialog", "agent_needs_input", "elicitation_url_dialog"):
                title, tags, prio = "Claude has a question", ["question"], 4
            else:
                return {"ok": True, "skipped": ntype}
            ev = self._add_event({"kind": "attention", "title": f"{title}{' · ' + project if project else ''}",
                                  "message": _short(data.get("message", ""), 400), "cwd": cwd,
                                  "session_id": sid, "notification_type": ntype})
        else:
            return {"ok": False, "error": f"unhandled event {name}"}
        await self.ctx.broadcast({"type": "claude_event", "event": ev})
        where = f" in {project}" if project else ""
        spoken = (f"Heads up. Claude finished{where}." if ev["kind"] == "done"
                  else f"Claude needs you{where}. {ev['message']}" if ev["message"] else f"Claude needs you{where}.")
        await self.ctx.nova.announce(spoken, "claude")
        if self.ctx.should_push():
            await self.ctx.push(ev["title"], ev["message"] or " ", tags=tags, priority=prio,
                                click=self.ctx.base_url() + "/#claude")
        return {"ok": True}

    # ---------------------------------------------------------- permissions
    async def permission_request(self, data: dict) -> dict:
        """Called by the hook. Returns {"behavior": "allow"|"deny"} or {} (= ask normally)."""
        if not self.ctx.away:
            return {}
        cwd = data.get("cwd", "")
        sid = data.get("session_id", "")
        info = {"tool": data.get("tool_name", ""),
                "detail": describe_tool(data.get("tool_name", ""), data.get("tool_input") or {}),
                "cwd": cwd, "project": _project(cwd), "session_id": sid}
        p = Pending(info)
        self.pending[p.id] = p
        self.recent_permission[sid] = time.time()
        await self.ctx.broadcast({"type": "claude_pending", "pending": p.public()})
        await self.ctx.nova.announce(f"Claude is asking to use {info['tool'] or 'a tool'}{' in ' + info['project'] if info['project'] else ''}. Allow or deny on your phone.", "claude")
        actions = None
        if self.ctx.cfg["ntfy"].get("action_buttons"):
            base = self.ctx.base_url()
            actions = [
                {"action": "http", "label": "Allow", "url": f"{base}/decide/{p.id}/{p.nonce}/allow", "method": "POST", "clear": True},
                {"action": "http", "label": "Deny", "url": f"{base}/decide/{p.id}/{p.nonce}/deny", "method": "POST", "clear": True},
            ]
        await self.ctx.push(f"Allow? {info['project'] or 'Claude'}", info["detail"], tags=["lock"],
                            priority=5, click=self.ctx.base_url() + "/#claude", actions=actions)
        timeout = float(self.ctx.cfg.get("claude_approval_timeout", 300))
        try:
            decision = await asyncio.wait_for(asyncio.shield(p.future), timeout)
        except asyncio.TimeoutError:
            decision = {}
        finally:
            self.pending.pop(p.id, None)
            self.recent_permission[sid] = time.time()
            await self.ctx.broadcast({"type": "claude_resolved", "id": p.id,
                                      "behavior": (decision or {}).get("behavior", "timeout")})
        if decision:
            self._add_event({"kind": "decision", "title": f"{'Allowed' if decision['behavior'] == 'allow' else 'Denied'}: {info['detail']}",
                             "message": "", "cwd": cwd, "session_id": sid})
        return decision

    def decide(self, rid: str, behavior: str, message: str = "", nonce: str = None) -> bool:
        p = self.pending.get(rid)
        if not p or p.future.done() or behavior not in ("allow", "deny"):
            return False
        if nonce is not None and not secrets.compare_digest(nonce, p.nonce):
            return False
        d = {"behavior": behavior}
        if behavior == "deny":
            d["message"] = message or "Denied from phone (Tether)."
        p.future.set_result(d)
        return True

    # ----------------------------------------------------------- Ask Claude
    async def start_run(self, prompt: str, cwd: str, mode: str, resume: str = "") -> Run:
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("Claude Code (claude) is not on PATH on this PC")
        if mode not in RUN_MODES:
            raise ValueError(f"mode must be one of {RUN_MODES}")
        if not Path(cwd).is_dir():
            raise ValueError(f"folder not found: {cwd}")
        run = Run(prompt, cwd, mode, resume)
        self.runs[run.id] = run
        while len(self.runs) > 20:
            self.runs.pop(next(iter(self.runs)))
        args = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose", "--permission-mode", mode]
        if resume:
            args += ["--resume", resume]
        env = dict(os.environ, TETHER_HEADLESS="1")
        run.proc = await asyncio.create_subprocess_exec(
            *args, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=32 * 1024 * 1024,
            creationflags=0x08000000)  # CREATE_NO_WINDOW: no console window pops up
        run.status = "running"
        await self.ctx.broadcast({"type": "run_update", "run": run.summary()})
        asyncio.create_task(self._pump(run))
        return run

    async def _emit(self, run: Run, item: dict) -> None:
        run.events.append(item)
        await self.ctx.broadcast({"type": "run_event", "run_id": run.id, "item": item})

    async def _pump(self, run: Run) -> None:
        err_task = asyncio.create_task(run.proc.stderr.read())
        async for raw in run.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                await self._emit(run, {"kind": "log", "text": line[:500]})
                continue
            t = msg.get("type")
            if msg.get("session_id"):
                run.session_id = msg["session_id"]
            if t == "assistant":
                for block in (msg.get("message") or {}).get("content") or []:
                    if block.get("type") == "text" and block.get("text", "").strip():
                        await self._emit(run, {"kind": "text", "text": block["text"]})
                    elif block.get("type") == "tool_use":
                        await self._emit(run, {"kind": "tool", "text": describe_tool(block.get("name", ""), block.get("input") or {})})
            elif t == "user":
                for block in (msg.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                        content = block.get("content")
                        if isinstance(content, list):
                            content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
                        await self._emit(run, {"kind": "tool_error", "text": _short(str(content), 300)})
            elif t == "result":
                run.cost = msg.get("total_cost_usd")
                await self._emit(run, {"kind": "result", "text": msg.get("result") or "",
                                       "error": bool(msg.get("is_error")), "cost": run.cost})
        err = (await err_task).decode("utf-8", "replace").strip()
        code = await run.proc.wait()
        if run.status != "stopped":
            run.status = "done" if code == 0 else "failed"
        if err and code != 0:
            await self._emit(run, {"kind": "log", "text": _short(err, 1000)})
        await self.ctx.broadcast({"type": "run_update", "run": run.summary()})
        title = {"done": "Claude finished (from phone)", "failed": "Claude run failed", "stopped": "Claude run stopped"}[run.status]
        last = next((e["text"] for e in reversed(run.events) if e["kind"] in ("result", "text")), "")
        first = " ".join(last.split())
        first = first.split(". ")[0][:160].rstrip(".") + "." if first else ""
        spoken = {"done": f"Claude finished the task in {_project(run.cwd)}. {first}",
                  "failed": f"The Claude task in {_project(run.cwd)} failed.",
                  "stopped": f"The Claude task in {_project(run.cwd)} was stopped."}[run.status]
        await self.ctx.nova.announce(spoken.strip(), "claude")
        if self.ctx.should_push():
            await self.ctx.push(f"{title} · {_project(run.cwd)}", _short(last, 300) or " ",
                                tags=["robot"], click=self.ctx.base_url() + "/#claude")

    async def stop_run(self, run_id: str) -> bool:
        run = self.runs.get(run_id)
        if not run or not run.proc or run.proc.returncode is not None:
            return False
        run.status = "stopped"
        run.proc.terminate()
        return True
