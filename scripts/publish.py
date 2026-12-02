#!/usr/bin/env python3
"""
One-click publisher: safety scan -> commit -> push to GitHub (standard library only).

  python scripts/publish.py                  first time AND every later time
  python scripts/publish.py -m "my message"  with your own commit message
  python scripts/publish.py --yes            ask nothing

First time it also: prepares the folder (scripts/prepare_repo.py), runs `git init`, creates the GitHub repository (automatically when the
GitHub CLI `gh` is installed, otherwise it opens the 'new repository' page and waits for you), installs a pre-commit safety hook,
and prints the one-line PowerShell installer for new computers.

Nothing is uploaded if the secret / personal-data scan finds anything.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OWNER = "merajahmad1150"
REPO = "YouTubeRecorder"
BRANCH = "main"
REMOTE_URL = os.environ.get("YTR_REMOTE_URL") or f"https://github.com/{OWNER}/{REPO}.git"
INSTALL_ONELINER = f"irm https://raw.githubusercontent.com/{OWNER}/{REPO}/{BRANCH}/install.ps1 | iex"
HOOK = """#!/bin/sh
# installed by scripts/publish.py - blocks a commit that contains secrets or personal data
PY=".venv311/Scripts/python.exe"; [ -x "$PY" ] || PY="python"
"$PY" scripts/check_secrets.py --quiet || { "$PY" scripts/check_secrets.py | tail -40; exit 1; }
"""


def ts() -> str:
    return time.strftime("%H:%M:%S")


def say(msg: str) -> None:
    print(f"[{ts()}] {msg}", flush=True)


def die(msg: str, code: int = 1):
    print(f"\n[{ts()}] STOPPED: {msg}\n", flush=True)
    sys.exit(code)


def git(*args: str, check: bool = False, show: bool = False) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT=os.environ.get("GIT_TERMINAL_PROMPT", "1"))
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=not show, text=True, encoding="utf-8", errors="replace", env=env)
    if check and r.returncode != 0:
        die(f"git {' '.join(args)} failed:\n{(r.stderr or r.stdout or '').strip()}")
    return r


def git_heartbeat(*args: str, limit: int = 600) -> int:
    """Run a slow git command and say every 10 seconds that it is still working (a silent window looks like a hang)."""
    t0 = time.monotonic()
    proc = subprocess.Popen(["git", *args], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    while True:
        try:
            o, _ = proc.communicate(timeout=10)
            if o and o.strip():
                print(o.strip()[-1500:])
            return proc.returncode
        except subprocess.TimeoutExpired:
            el = time.monotonic() - t0
            say(f"  ... git {args[0]} is still working ({el:.0f}s). Normal for a few seconds; if this goes on, a big folder is not ignored.")
            if el > limit:
                proc.kill()
                die(f"git {args[0]} ran for more than {limit}s and was stopped. Run  git status --short | more  to see which folder is huge and add it to .gitignore.")


SUSPICIOUS = ("browser_profile", "browser-profile", "cookies", "user data", "chrome-profile", "brave-profile", "node_modules")


def preflight() -> None:
    """Before anything is staged: look for new folders that are huge or private (a browser profile, recordings ...)."""
    say("STEP 2a Checking for huge or private folders that are not ignored (takes a few seconds) ...")
    entries = [e for e in out("ls-files", "-o", "--exclude-standard", "--directory").splitlines() if e]
    bad = []
    for e in entries:
        pth = ROOT / e
        if not pth.is_dir():
            continue
        n, size, t0 = 0, 0, time.monotonic()
        for dp, _dns, fns in os.walk(pth):
            for fn in fns:
                if fn == ".gitkeep":
                    continue
                n += 1
                try:
                    size += os.path.getsize(os.path.join(dp, fn))
                except OSError:
                    pass
            if n > 3000 or size > 200 * 2 ** 20 or time.monotonic() - t0 > 8:
                break
        name = e.rstrip("/").split("/")[-1].lower()
        if n > 3000 or size > 200 * 2 ** 20 or (n > 0 and any(k == name or name.startswith(k) for k in SUSPICIOUS)):
            bad.append((e, n, size))
    if bad:
        print("\n  These NEW folders would be uploaded but look private or huge:")
        for e, n, size in bad:
            print(f"     {e:<30} {n}{'+' if n > 3000 else ''} files, {size / 1048576:.0f} MB{'+' if size > 200 * 2 ** 20 else ''}")
        print("\n  Add each one to .gitignore (one line, e.g.  browser_profile/ ) and run this again.")
        die("Nothing was uploaded.", 2)


def out(*args: str) -> str:
    return (git(*args).stdout or "").strip()


def py_scripts(*args: str) -> int:
    return subprocess.run([sys.executable, str(ROOT / "scripts" / args[0]), *args[1:]], cwd=ROOT).returncode


def ensure_git() -> None:
    try:
        v = subprocess.run(["git", "--version"], capture_output=True, text=True)
    except FileNotFoundError:
        die("Git is not installed. Install it with:  winget install Git.Git   (then run this again)")
    say(v.stdout.strip())


def ensure_identity() -> None:
    if not out("config", "user.name") or not out("config", "user.email"):
        git("config", "user.name", OWNER, check=True)
        git("config", "user.email", f"{OWNER}@users.noreply.github.com", check=True)
        say(f"Git had no name/e-mail set - using {OWNER} / the GitHub no-reply address for this folder only.")


def install_hook() -> None:
    hooks = ROOT / ".git" / "hooks"
    if hooks.exists():
        h = hooks / "pre-commit"
        if not h.exists() or "publish.py" not in h.read_text(encoding="utf-8", errors="ignore"):
            h.write_text(HOOK, encoding="utf-8", newline="\n")
            try:
                h.chmod(0o755)
            except OSError:
                pass
            say("Safety hook installed: even a manual 'git commit' is now checked for secrets.")


def stop_tracking_ignored() -> None:
    files = [f for f in out("ls-files", "-ci", "--exclude-standard").splitlines() if f]
    if files:
        say(f"{len(files)} file(s) are ignored by .gitignore but were tracked earlier - removing them from Git (they stay on your PC).")
        for i in range(0, len(files), 50):
            git("rm", "--cached", "-q", "--", *files[i:i + 50], check=True)


def ensure_remote(auto: bool, browser: bool) -> None:
    if out("remote", "get-url", "origin"):
        return
    say(f"No GitHub repository linked yet: {OWNER}/{REPO}")
    if shutil.which("gh") and subprocess.run(["gh", "auth", "status"], capture_output=True).returncode == 0 and "YTR_REMOTE_URL" not in os.environ:
        say("GitHub CLI found and logged in - creating the repository for you ...")
        r = subprocess.run(["gh", "repo", "create", f"{OWNER}/{REPO}", "--public", "--description",
                            "Record exact parts of YouTube videos and pick the best screenshots (Windows, CPU-friendly)"], cwd=ROOT)
        if r.returncode == 0:
            git("remote", "add", "origin", REMOTE_URL, check=True)
            return
        say("gh could not create it (maybe it already exists) - continuing with the normal link.")
    elif "YTR_REMOTE_URL" not in os.environ:
        url = f"https://github.com/new?name={REPO}&visibility=public&description=Record+exact+parts+of+YouTube+videos+and+pick+the+best+screenshots"
        print("\n  ONE manual click (about 20 seconds):")
        print(f"   1. The page  {url}  opens in your browser (you are already signed in).")
        print("   2. Leave EVERY box empty (no README, no .gitignore, no license) and press the green 'Create repository' button.")
        if browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        if not auto:
            input("   3. Come back here and press Enter ... ")
    git("remote", "add", "origin", REMOTE_URL, check=True)


def push(auto: bool) -> bool:
    git("branch", "-M", BRANCH)
    say("Uploading to GitHub (a sign-in window may appear the first time) ...")
    r = git("push", "-u", "origin", BRANCH, show=True)
    if r.returncode == 0:
        return True
    say("The push was refused - trying to merge with what is already on GitHub once ...")
    r = git("pull", "--rebase", "--allow-unrelated-histories", "origin", BRANCH, show=True)
    if r.returncode != 0:
        git("rebase", "--abort")
        die("GitHub already contains different files and they could not be merged automatically.\n"
            "  Easiest fix: delete the empty repository on github.com (Settings -> Delete), create it again WITHOUT any files, run this again.")
    return git("push", "-u", "origin", BRANCH, show=True).returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-m", "--message", help="commit message")
    ap.add_argument("--yes", action="store_true", help="ask nothing")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    say(f"=== Publish {REPO} to GitHub ({OWNER}) ===")
    ensure_git()
    marker = ROOT / "scripts" / ".prepared"
    if not marker.exists() or (ROOT / "gui").exists() or (ROOT / "SETUP.md").exists():
        say("STEP 1  Preparing the folder (secret scan report, rename gui -> ui, clean-up) ...")
        rc = py_scripts("prepare_repo.py", *(["--yes"] if a.yes else []))
        if rc != 0:
            die("The preparation step did not finish - nothing was uploaded.")
    if not (ROOT / ".git").exists():
        git("init", "-b", BRANCH, check=True)
        say("Git repository created in this folder.")
    else:
        say("Git repository found in this folder.")
    for stale in (ROOT / ".git" / "index.lock",):
        if stale.exists():
            stale.unlink()
            say("Removed a leftover .git/index.lock from an interrupted run.")
    ensure_identity()
    install_hook()
    stop_tracking_ignored()
    preflight()
    say("STEP 2  Staging the files (git add) ...")
    if git_heartbeat("add", "-A") != 0:
        die("git add failed (see the message above).")
    say("STEP 2b Safety scan of everything that would be uploaded ...")
    if py_scripts("check_secrets.py") != 0:
        git("reset", "-q")
        die("Secrets or personal data were found (listed above). NOTHING was uploaded.\n"
            "  Fix the lines shown, or add the file to .gitignore, then run this again.", 2)
    if py_scripts("check_requirements.py") != 0:
        say("WARNING: the dependency check found a missing package (listed above) - the upload continues, please fix it later.")
    changed = [l for l in out("diff", "--cached", "--name-only").splitlines() if l]
    if changed:
        msg = a.message or f"Update {time.strftime('%Y-%m-%d %H:%M')}: {len(changed)} file(s) - " + ", ".join(Path(c).name for c in changed[:4]) + (" ..." if len(changed) > 4 else "")
        say(f"STEP 3  Committing {len(changed)} changed file(s): {msg}")
        git("commit", "-q", "-m", msg, check=True)
    else:
        say("STEP 3  Nothing new to commit.")
    say("STEP 4  Connecting to GitHub ...")
    ensure_remote(a.yes, not a.no_browser)
    if not push(a.yes):
        die("The upload failed (see the git message above). Typical causes: not signed in to GitHub in Git Credential Manager, or no internet.")
    print("\n" + "=" * 78)
    say("DONE - published.")
    print(f"  Repository:         https://github.com/{OWNER}/{REPO}")
    print("  Install on ANY Windows PC - paste this into PowerShell:\n")
    print(f"      {INSTALL_ONELINER}\n")
    print("  Next time you change something, just double-click  Push_Changes.bat")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
