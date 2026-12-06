"""Publishes a new Tether version: every installed copy then updates itself.

    python tools/release.py "What's new in this version"            (3.0.0 -> 3.0.1)
    python tools/release.py "Big new feature" --minor               (3.0.1 -> 3.1.0)
    python tools/release.py "Rewrite" --major                       (3.1.0 -> 4.0.0)

It raises VERSION in pc/server.py, commits everything, tags, pushes and creates the GitHub release.
Needs git and the GitHub CLI (gh) signed in.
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
    run("git", "add", "-A")
    if run("git", "status", "--porcelain", capture=True):
        run("git", "commit", "-q", "-m", f"Tether {new}: {notes}")
    run("git", "tag", "-a", tag, "-m", notes)
    run("git", "push", "-q", "origin", "HEAD", "--tags")
    run(gh_path(), "release", "create", tag, "--title", f"Tether {new}", "--notes", notes, "--latest")
    print(f"Done. Installed copies will update to {new} within a few hours (or now from Settings > Updates).")


if __name__ == "__main__":
    main()
