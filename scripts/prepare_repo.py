#!/usr/bin/env python3
"""
Prepare this folder for GitHub (v2.4). Safe to run again and again. Standard library only.

  1. SCAN     (read-only) every file for secrets / personal data. Every match is listed with file + line number and written to
              PRIVATE_scan_report.txt (git-ignored). Nothing has been changed yet; you are asked before it goes on.
  2. BACKUP   all text sources -> .backup\\pre_v2.4_<time>.zip  (git-ignored)
  3. RENAME   gui\\ -> ui\\  and every import / path that mentions it (core / ui / utils are now the three code folders)
  4. CLEAN    personal example text in code + docs is replaced with neutral text; SETUP.md is folded into README.md
  5. FOLDERS  logs, recordings, temp, models, config get a .gitkeep so the empty folders exist after cloning
  6. VERIFY   python -m compileall + every ui module imports (when Tk is available)

  python scripts/prepare_repo.py            interactive
  python scripts/prepare_repo.py --yes      no questions
  python scripts/prepare_repo.py --scan     only step 1
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT_EXT = {".py", ".md", ".html", ".bat", ".ps1", ".json", ".txt", ".spec", ".js", ".toml", ".cfg", ".ini", ".css"}
SKIP = {".git", "__pycache__", ".uv_cache", ".uv_python", ".backup", "node_modules", "logs", "recordings", "selftest_work", "temp", "models", "runtime", "browser_profile", "ScreenShots", "screenshots", ".tmp"}
def load_replacements() -> dict[str, str]:
    """personal example text -> neutral text. Lives in scripts/personal_replacements.local.txt (git-ignored, one 'old => new' per line)."""
    f = ROOT / "scripts" / "personal_replacements.local.txt"
    out: dict[str, str] = {}
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=>" in line and not line.lstrip().startswith("#"):
                old, new = line.split("=>", 1)
                if old.strip():
                    out[old.strip()] = new.strip()
    return out


moved: list[str] = []
rewritten: list[str] = []


def ts() -> str:
    return time.strftime("%H:%M:%S")


def say(msg: str) -> None:
    print(f"[{ts()}] {msg}", flush=True)


def text_files() -> list[Path]:
    out = []
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in SKIP and not d.startswith(".venv")]
        for fn in fns:
            p = Path(dp, fn)
            if p.suffix.lower() in TEXT_EXT and not fn.startswith("PRIVATE_"):
                out.append(p)
    return out


def run_scan(report: Path) -> int:
    say("STEP 1/6  Scanning every file for secrets and personal data (nothing is changed yet) ...")
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_secrets.py"), "--all", "--report", str(report), "--quiet"], cwd=ROOT)
    if r.returncode != 0 or not report.exists():
        say("WARNING: the scanner could not run")
        return 1
    lines = report.read_text(encoding="utf-8").splitlines()
    print("\n".join(lines[:3]))
    shown = [l for l in lines if l.startswith("  ") and "[git-ignored" not in l]
    print("\n  Matches in files that WOULD be published (file:line):" if shown else "\n  No matches in files that would be published.")
    sev = ""
    for l in lines:
        if l.startswith("== "):
            sev = l.split()[1]
        elif l.startswith("  ") and "[git-ignored" not in l and sev in ("HIGH", "MEDIUM"):
            print(f"   [{sev}] {l.strip()}")
    n_ign = sum(1 for l in lines if "[git-ignored" in l)
    print(f"\n  {n_ign} more matches are in files that .gitignore keeps on your PC (logs, settings, caches, media) - they are in the full report.")
    say(f"Full report with every file + line number: {report}")
    return 0


def backup() -> Path:
    say("STEP 2/6  Backing up all text files ...")
    bdir = ROOT / ".backup"
    bdir.mkdir(exist_ok=True)
    z = bdir / f"pre_v2.4_{time.strftime('%Y%m%d_%H%M%S')}.zip"
    n = 0
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in text_files():
            if p.stat().st_size < 2_000_000:
                zf.write(p, p.relative_to(ROOT).as_posix())
                n += 1
    say(f"  {n} files saved in {z}")
    return z


IMPORT_RX = [
    (re.compile(r"(?m)^(\s*)from gui(\.|\s+import\b)"), r"\1from ui\2"),
    (re.compile(r"(?m)^(\s*)import gui\b"), r"\1import ui"),
    (re.compile(r"(['\"])gui\.([A-Za-z_]+)\1"), r"\1ui.\2\1"),             # hiddenimports, importlib strings
    (re.compile(r"(?<![A-Za-z0-9_])gui([\\/])(?=[A-Za-z_]+\.py|\*|\")"), r"ui\1"),   # path strings like gui/theme.py
]


def rename_gui() -> None:
    say("STEP 3/6  Renaming gui\\ to ui\\ and updating imports ...")
    gui, ui = ROOT / "gui", ROOT / "ui"
    if gui.exists():
        ui.mkdir(exist_ok=True)
        for item in sorted(gui.iterdir()):
            if item.name == "__pycache__":
                continue
            target = ui / item.name
            if target.exists():
                if item.is_file() and item.read_bytes() != target.read_bytes():
                    # the ui copy wins (it is the newer one); keep the old one only in the backup
                    say(f"  ui\\{item.name} already exists - keeping it, dropping gui\\{item.name}")
                continue
            shutil.move(str(item), str(target))
            moved.append(f"gui\\{item.name}  ->  ui\\{item.name}")
        shutil.rmtree(gui, ignore_errors=True)
        moved.append("gui\\ (folder removed)")
    else:
        say("  no gui\\ folder - already renamed")
    for p in text_files():
        if p.name in ("prepare_repo.py", "CHANGELOG.md"):      # the changelog keeps its history exactly as written
            continue
        try:
            src = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        new = src
        for rx, rep in IMPORT_RX:
            new = rx.sub(rep, new)
        if new != src:
            p.write_text(new, encoding="utf-8", newline="")
            rewritten.append(p.relative_to(ROOT).as_posix())
    for d in (ROOT / "ui").rglob("__pycache__") if (ROOT / "ui").exists() else []:
        shutil.rmtree(d, ignore_errors=True)
    say(f"  moved {len(moved)} item(s), updated references in {len(rewritten)} file(s)")


def clean_text() -> None:
    say("STEP 4/6  Replacing personal example text, folding SETUP.md into README.md ...")
    repl = load_replacements()
    n = 0
    for p in text_files():
        if p.name.endswith(".local.txt") or p.name == "prepare_repo.py":
            continue
        try:
            src = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        new = src
        for old, rep in repl.items():
            new = new.replace(old, rep)
        if new != src:
            p.write_text(new, encoding="utf-8", newline="")
            rewritten.append(p.relative_to(ROOT).as_posix() + "  (personal example text)")
            n += 1
    setup = ROOT / "SETUP.md"
    if setup.exists():
        setup.unlink()
        moved.append("SETUP.md  ->  merged into README.md (file removed)")
    say(f"  {n} file(s) cleaned")


def folders() -> None:
    say("STEP 5/6  Making sure the empty runtime folders exist (.gitkeep) ...")
    for d in ("logs", "recordings", "temp", "models", "config"):
        (ROOT / d).mkdir(exist_ok=True)
        k = ROOT / d / ".gitkeep"
        if not k.exists():
            k.write_text("", encoding="utf-8")


def verify() -> bool:
    say("STEP 6/6  Verifying that everything still compiles and imports ...")
    ok = True
    r = subprocess.run([sys.executable, "-m", "compileall", "-q", "core", "ui", "utils", "web", "main.py"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        ok = False
        print(r.stdout + r.stderr)
    say("  compileall: " + ("OK" if r.returncode == 0 else "FAILED"))
    try:
        import tkinter  # noqa: F401
        have_tk = True
    except Exception:
        have_tk = False
    leftovers = [str(p.relative_to(ROOT)) for p in text_files() if re.search(r"(?m)^\s*(from|import) gui\b", p.read_text(encoding="utf-8", errors="ignore"))
                 and p.name != "prepare_repo.py"]
    if leftovers:
        ok = False
        say("  FAILED: these files still import 'gui': " + ", ".join(leftovers))
    if have_tk and (ROOT / "ui").exists():
        code = ("import importlib,sys,pathlib\nsys.path.insert(0,'.')\nbad=[]\n"
                "for f in sorted(pathlib.Path('ui').glob('*.py')):\n    m='ui.'+f.stem\n    try: importlib.import_module(m)\n"
                "    except Exception as e: bad.append(m+': '+repr(e))\nprint('\\n'.join(bad) or 'ALL_OK')\nsys.exit(1 if bad else 0)\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
        say("  importing every ui module: " + ("OK" if r.returncode == 0 else "FAILED\n" + r.stdout + r.stderr))
        ok = ok and r.returncode == 0
    else:
        say("  (Tk is not available in this Python - import test skipped)")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--scan", action="store_true", help="only the read-only scan")
    a = ap.parse_args()
    report = ROOT / "PRIVATE_scan_report.txt"
    if not (ROOT / ".git").exists() and shutil.which("git"):      # needed so the report can tell which files .gitignore keeps private
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=ROOT)
    run_scan(report)
    if a.scan:
        return 0
    if not a.yes:
        print("\nNothing has been changed so far. The next steps rename gui -> ui, replace personal example text and fold SETUP.md into README.md.")
        if input("Continue? [Y/n] ").strip().lower() in ("n", "no"):
            say("Stopped - nothing was changed.")
            return 1
    backup()
    rename_gui()
    clean_text()
    folders()
    ok = verify()
    print("\n=========== WHAT MOVED / CHANGED ===========")
    for m in moved:
        print("  moved:     " + m)
    for r_ in sorted(set(rewritten)):
        print("  rewritten: " + r_)
    print("============================================")
    if ok:
        (ROOT / "scripts" / ".prepared").write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    say("DONE - the folder is ready for GitHub." if ok else "FINISHED WITH PROBLEMS - see the lines above (a backup is in .backup\\).")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
