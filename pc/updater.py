"""Auto-update from GitHub releases.

Every few hours Tether asks GitHub for the latest release of its repo. If it's newer than the running
version, the app shows "Tether X is out" and (with auto-install on) updates itself when nothing is running:

  * Downloaded copy (ZIP): fetches the release ZIP, copies the new files over this folder (your settings,
    memory and history in pc/data are never touched), installs any new Python packages, restarts.
  * Git clone: runs `git pull --ff-only` instead, so a developer's own work is never overwritten.
  * Windows app (Tether.exe): fetches the release's Tether-PC.zip (app + Python + packages), unpacks it next to
    your data, and hands over to swap.ps1, which waits for Tether to close, swaps the files and starts it again.
"""
import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import aiohttp

import config

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = Path(os.environ["TETHER_APP_DIR"]) if os.environ.get("TETHER_APP") and os.environ.get("TETHER_APP_DIR") else None
PC_ZIP = "tether-pc.zip"
MAX_ZIP = 400 * 1024 * 1024
SKIP = {".git", "data", "__pycache__", ".venv", "venv"}
NO_WINDOW = 0x08000000


def parse(v: str) -> tuple:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


class Updater:
    def __init__(self, ctx, version: str):
        self.ctx = ctx
        self.version = version
        self.latest = None        # {"tag", "version", "notes", "url", "zip", "published"}
        self.checked = 0.0
        self.error = ""
        self.busy = ""            # "", "checking", "installing"
        self.is_git = (ROOT / ".git").exists() and not APP_DIR
        self.packaged = APP_DIR is not None
        if self.packaged:   # a swap that never happened must not make the app close on every restart
            try:
                (update_dir() / "swap.pending").unlink(missing_ok=True)
            except OSError:
                pass

    @property
    def cfg(self) -> dict:
        return self.ctx.cfg["update"]

    def available(self) -> bool:
        if not self.latest or parse(self.latest["version"]) <= parse(self.version):
            return False
        return not self.packaged or bool(self.latest.get("pc_zip"))   # the app needs the release's Tether-PC.zip

    def public(self) -> dict:
        return {"current": self.version, "latest": self.latest, "available": self.available(),
                "checked": self.checked, "error": self.error, "busy": self.busy, "git": self.is_git, "app": self.packaged,
                "auto_check": self.cfg.get("auto_check", True), "auto_install": self.cfg.get("auto_install", True),
                "repo": self.cfg.get("repo", "")}

    async def _announce_state(self):
        await self.ctx.broadcast({"type": "update", "update": self.public()})

    # ------------------------------------------------------------------ check
    async def check(self) -> dict:
        repo = self.cfg.get("repo", "").strip()
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ValueError("no GitHub repo set for updates")
        self.busy, self.error = "checking", ""
        await self._announce_state()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.get(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "Tether-updater"}) as r:
                    if r.status == 404:   # no releases yet
                        d = None
                    elif r.status != 200:
                        raise RuntimeError(f"GitHub answered {r.status}")
                    else:
                        d = await r.json()
            self.latest = d and {"tag": d["tag_name"], "version": d["tag_name"].lstrip("vV"), "notes": (d.get("body") or "")[:2000],
                                 "url": d.get("html_url", ""), "zip": d.get("zipball_url", ""), "published": d.get("published_at", ""),
                                 "pc_zip": _asset(d, repo, PC_ZIP), "apk": _asset(d, repo, ".apk")}
            self.checked = time.time()
        except Exception as e:
            self.error = f"couldn't check for updates: {e}"
            raise RuntimeError(self.error)
        finally:
            self.busy = ""
            await self._announce_state()
        return self.public()

    # ------------------------------------------------------------------ install
    async def install(self) -> str:
        if not self.available():
            raise ValueError("already up to date")
        if self.busy:
            raise ValueError("an update is already running")
        self.busy, self.error = "installing", ""
        await self._announce_state()
        await self.ctx.broadcast({"type": "toast", "text": f"Updating Tether to {self.latest['version']}…"})
        try:
            req_before = (ROOT / "pc" / "requirements.txt").read_bytes() if (ROOT / "pc" / "requirements.txt").exists() else b""
            if self.packaged:
                out = await self._stage_app_update()
            elif self.is_git:
                out = await asyncio.to_thread(self._git_pull)
            else:
                out = await self._replace_from_zip()
            if not self.packaged and (ROOT / "pc" / "requirements.txt").read_bytes() != req_before:
                await asyncio.to_thread(self._pip_install)
        except Exception as e:
            self.busy, self.error = "", f"update failed: {e}"
            await self._announce_state()
            raise RuntimeError(self.error)
        (config.DATA_DIR / "just_updated.json").write_text(json.dumps(
            {"from": self.version, "to": self.latest["version"], "notes": self.latest["notes"][:600]}), encoding="utf-8")
        await self.ctx.broadcast({"type": "restarting"})
        await self.ctx.nova.stop_brains()
        self.ctx.stop_hotkey()
        if self.packaged:   # swap.ps1 takes over once this server and Tether.exe have closed
            asyncio.get_running_loop().call_later(0.8, os._exit, 0)
        else:
            asyncio.get_running_loop().call_later(0.8, restart)
        return out

    # ------------------------------------------------------------------ Windows app
    async def _stage_app_update(self) -> str:
        upd = update_dir()
        shutil.rmtree(upd, ignore_errors=True)
        upd.mkdir(parents=True, exist_ok=True)
        zpath = upd / "Tether-PC.zip"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=900)) as s:
            async with s.get(self.latest["pc_zip"], headers={"User-Agent": "Tether-updater"}) as r:
                if r.status != 200:
                    raise RuntimeError(f"download failed ({r.status})")
                got = 0
                with open(zpath, "wb") as f:
                    async for chunk in r.content.iter_chunked(1 << 16):
                        got += len(chunk)
                        if got > MAX_ZIP:
                            raise RuntimeError("the download is too big")
                        f.write(chunk)
        return await asyncio.to_thread(self._unpack_app, zpath, upd)

    def _unpack_app(self, zpath: Path, upd: Path) -> str:
        new = upd / "new"
        with zipfile.ZipFile(zpath) as z:
            for n in z.namelist():
                if n.startswith("/") or ".." in Path(n).parts or ":" in n:
                    raise RuntimeError("bad file in the update")
            z.extractall(new)
        zpath.unlink()
        src = new
        if not (src / "Tether.exe").is_file():
            tops = [d for d in new.iterdir() if d.is_dir()]
            if len(tops) == 1:
                src = tops[0]
        for need in ("Tether.exe", "python/pythonw.exe", "app/pc/server.py", "app/web/index.html"):
            if not (src / need).is_file():
                raise RuntimeError("the download doesn't look like the Tether app")
        swap = src / "swap.ps1" if (src / "swap.ps1").is_file() else APP_DIR / "swap.ps1"
        shutil.copy2(swap, upd / "swap.ps1")
        # swap.pending tells Tether.exe an update is waiting (it starts swap.ps1 itself if this launch fails)
        (upd / "swap.pending").write_text(json.dumps({"pid": os.getpid(), "src": str(src), "dest": str(APP_DIR)}), encoding="utf-8")
        # Windows PowerShell needs a console: a hidden one (CREATE_NO_WINDOW), not a detached process
        subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                          "-File", str(upd / "swap.ps1"), "-ServerPid", str(os.getpid()), "-Src", str(src), "-Dest", str(APP_DIR)],
                         cwd=str(upd), creationflags=0x200 | NO_WINDOW, close_fds=True)
        return "staged the new app"

    def _git_pull(self) -> str:
        r = subprocess.run(["git", "-C", str(ROOT), "pull", "--ff-only"], capture_output=True, text=True,
                           timeout=120, creationflags=NO_WINDOW)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or "git pull failed")
        return r.stdout.strip()

    async def _replace_from_zip(self) -> str:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as s:
            async with s.get(self.latest["zip"], headers={"User-Agent": "Tether-updater"}) as r:
                if r.status != 200:
                    raise RuntimeError(f"download failed ({r.status})")
                data = await r.read()
        return await asyncio.to_thread(self._unpack, data)

    def _unpack(self, data: bytes) -> str:
        with tempfile.TemporaryDirectory(prefix="tether-update-") as tmp:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for n in z.namelist():  # refuse paths that try to escape the folder
                    if n.startswith("/") or ".." in Path(n).parts:
                        raise RuntimeError("bad file in the update")
                z.extractall(tmp)
            tops = [p for p in Path(tmp).iterdir() if p.is_dir()]
            src = tops[0] if len(tops) == 1 else Path(tmp)
            if not (src / "pc" / "server.py").is_file() or not (src / "web" / "index.html").is_file():
                raise RuntimeError("the download doesn't look like Tether")
            n = 0
            for path in src.rglob("*"):
                rel = path.relative_to(src)
                if any(part in SKIP for part in rel.parts) or path.is_dir():
                    continue
                dest = ROOT / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp_dest = dest.with_name(dest.name + ".new")
                shutil.copy2(path, tmp_dest)
                os.replace(tmp_dest, dest)
                n += 1
        return f"replaced {n} files"

    def _pip_install(self):
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
                        str(ROOT / "pc" / "requirements.txt")], timeout=600, creationflags=NO_WINDOW)

    # ------------------------------------------------------------------ background
    def idle(self) -> bool:
        n = self.ctx.nova
        runs = [r for r in self.ctx.bridge.runs.values() if r.status in ("starting", "running")]
        return not n.busy() and not runs and not self.ctx.bridge.pending and not n.pc_speaking

    async def loop(self):
        await asyncio.sleep(20)
        while True:
            hours = float(self.cfg.get("check_hours", 6))
            if self.cfg.get("auto_check", True) and time.time() - self.checked > hours * 3600:
                try:
                    await self.check()
                    if self.available():
                        await self.ctx.nova.notify(
                            f"Tether {self.latest['version']} is out."
                            + (" I'll install it the next time nothing is running." if self.cfg.get("auto_install", True)
                               else " Update it from Settings."), "update", "Update", toast=False)
                except Exception as e:
                    print(f"[update] {e}")
            if self.available() and self.cfg.get("auto_install", True) and self.idle():
                await asyncio.sleep(30)  # make sure it stays idle for a bit
                if self.idle():
                    try:
                        await self.install()
                    except Exception as e:
                        print(f"[update] {e}")
                        self.checked = time.time()  # don't hammer a broken update; try again next check
            await asyncio.sleep(60)


def update_dir() -> Path:
    return Path(os.environ.get("TETHER_UPDATE_DIR") or (config.DATA_DIR.parent / "update"))


def _asset(release: dict, repo: str, suffix: str) -> str:
    """Download link of the release file whose name ends with `suffix`, only if it is on this repo's releases."""
    prefix = f"https://github.com/{repo}/releases/download/"
    for a in release.get("assets") or []:
        url = a.get("browser_download_url", "")
        if a.get("name", "").lower().endswith(suffix) and url.startswith(prefix):
            return url
    return ""


def restart():
    """Starts a fresh copy of the server once this one has exited, then exits."""
    server = ROOT / "pc" / "server.py"
    exe = sys.executable
    console = Path(exe).name.lower() == "python.exe"
    args = [a for a in sys.argv[1:] if a != "--open"]
    script = (
        "import os,sys,time,subprocess,psutil\n"
        f"pid={os.getpid()}\n"
        "end=time.time()+20\n"
        "while psutil.pid_exists(pid) and time.time()<end: time.sleep(0.2)\n"
        f"subprocess.Popen([{exe!r},{str(server)!r}]+{args!r},cwd={str(server.parent)!r},"
        f"creationflags={0x10 if console else 0x08}|0x200)\n"   # new console (or none) + new process group
    )
    subprocess.Popen([exe, "-c", script], cwd=str(server.parent), creationflags=0x08 | 0x200 | NO_WINDOW)
    os._exit(0)
