"""Publishes a new Tether version: every installed copy then updates itself.

    python tools/release.py "What's new in this version"            (3.0.0 -> 3.0.1)
    python tools/release.py "Big new feature" --minor               (3.0.1 -> 3.1.0)
    python tools/release.py "Rewrite" --major                       (3.1.0 -> 4.0.0)

It raises VERSION in pc/server.py, builds the phone app (dist/Tether.apk) and the Windows app
(dist/Tether-PC.zip, plus the speech engine dist/Tether-Voice.zip), commits everything, tags, pushes and creates the GitHub release with both files.
Every copy then updates itself: the PC app, the phone app, and copies running from source.
Needs git, the GitHub CLI (gh) signed in, and the build tools build-android.ps1 / build-pc.ps1 use.
  --no-apps   publish without building the apps (source-only release)
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "pc" / "server.py"


def run(*args, capture=False):
    r = subprocess.run(args, cwd=ROOT, text=True, capture_output=capture)
    if r.returncode != 0:
        sys.exit(f"failed: {' '.join(args)}\n{(r.stderr or '') if capture else ''}")
    return (r.stdout or "").strip()


def gh_path() -> str:
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "gh-cli" / "bin" / "gh.exe"
    return str(local) if local.exists() else (shutil.which("gh") or sys.exit("GitHub CLI (gh) not found"))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    notes = args[0]
    src = SERVER.read_text(encoding="utf-8")
    m = re.search(r'VERSION = "(\d+)\.(\d+)\.(\d+)"', src)
    major, minor, patch = map(int, m.groups())
    if "--major" in sys.argv:
        major, minor, patch = major + 1, 0, 0
    elif "--minor" in sys.argv:
        minor, patch = minor + 1, 0
    elif "--same" not in sys.argv:
        patch += 1
    new = f"{major}.{minor}.{patch}"
    SERVER.write_text(src.replace(m.group(0), f'VERSION = "{new}"'), encoding="utf-8")
    tag = f"v{new}"
    print(f"Releasing {tag}")
    assets = []
    if "--no-apps" not in sys.argv:
        for script, out in (("build-android.ps1", "dist/Tether.apk"), ("build-pc.ps1", "dist/Tether-PC.zip")):
            print(f"Building {out}")
            r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / script)], cwd=ROOT)
            if r.returncode != 0:
                SERVER.write_text(src, encoding="utf-8")   # put the old version back
                sys.exit(f"{script} failed; nothing was published")
            assets.append(str(ROOT / out))
        assets.append(str(ROOT / "dist/Tether-Voice.zip"))  # built by build-pc.ps1; the app fetches it from the latest release
    run("git", "add", "-A")
    if run("git", "status", "--porcelain", capture=True):
        run("git", "commit", "-q", "-m", f"Tether {new}", "-m", notes,
            "-m", "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    run("git", "tag", "-a", tag, "-m", notes)
    run("git", "push", "-q", "origin", "HEAD", "--tags")
    run(gh_path(), "release", "create", tag, *assets, "--title", f"Tether {new}", "--notes", notes, "--latest")
    print(f"Done. Installed copies will update to {new} within a few hours (or now from Settings > Updates).")


if __name__ == "__main__":
    main()
