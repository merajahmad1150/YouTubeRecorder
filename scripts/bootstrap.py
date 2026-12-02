#!/usr/bin/env python3
"""
Requirements scan + installer helper for YouTube Recorder (standard library only).

  python scripts/bootstrap.py --check            only SHOW what is installed and what is missing (read-only, no questions)
  python scripts/bootstrap.py --install          check, show the table, ask, then install what is missing (used by install.ps1)

Everything is installed INSIDE the tool folder (FFmpeg -> runtime\\ffmpeg, Python and uv caches -> .uv_python / .uv_cache,
models -> models\\). The only things outside it: the optional Desktop shortcut and Windows' own temp folder while a download is running.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN = os.name == "nt"
FFMPEG_URLS = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
]
FACE_MODEL_URL = "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
REQUIRED_MODULES = [("websocket", "websocket-client"), ("flask", "flask"), ("waitress", "waitress"), ("numpy", "numpy")]
OPTIONAL_MODULES = [("mediapipe", "mediapipe  (face rating for screenshots)"), ("tkinterdnd2", "tkinterdnd2  (drag a link onto the link box)")]


def ts() -> str:
    return time.strftime("%H:%M:%S")


def say(msg: str) -> None:
    print(f"[{ts()}] {msg}", flush=True)


def venv_python(dest: Path) -> Path:
    return dest / ".venv311" / ("Scripts/python.exe" if WIN else "bin/python")


def venv_exe(dest: Path, name: str) -> Path:
    return dest / ".venv311" / ("Scripts/" + name + ".exe" if WIN else "bin/" + name)


def find_ffmpeg(dest: Path, name: str) -> str | None:
    exe = name + (".exe" if WIN else "")
    try:
        cfg = json.loads((dest / "config" / "settings.json").read_text(encoding="utf-8"))
        p = cfg.get("paths", {}).get(name, "")
        if p and Path(p).exists():
            return p
    except Exception:
        pass
    rt = dest / "runtime" / "ffmpeg"
    if rt.exists():
        for p in rt.rglob(exe):
            return str(p)
    return shutil.which(name)


def find_browser() -> str | None:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    la = os.environ.get("LOCALAPPDATA", "")
    cands = [rf"{pf}\BraveSoftware\Brave-Browser\Application\brave.exe", rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
             rf"{pf}\Google\Chrome\Application\chrome.exe", rf"{pf86}\Google\Chrome\Application\chrome.exe",
             rf"{la}\BraveSoftware\Brave-Browser\Application\brave.exe", rf"{la}\Google\Chrome\Application\chrome.exe"]
    for c in cands:
        if c and Path(c).exists():
            return c
    for n in ("brave", "chrome", "msedge", "google-chrome", "chromium"):
        p = shutil.which(n)
        if p:
            return p
    return None


def module_ok(py: Path, module: str) -> bool:
    try:
        return subprocess.run([str(py), "-c", f"import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('{module}') else 1)"],
                              capture_output=True, timeout=60).returncode == 0
    except Exception:
        return False


def detect(dest: Path, uv_hint: str | None = None) -> list[dict]:
    rows: list[dict] = []

    def add(name, ok, required, where, todo, size=""):
        rows.append({"name": name, "ok": bool(ok), "required": required, "where": where, "todo": todo, "size": size})

    add("Python 3.10 - 3.12", (3, 10) <= sys.version_info[:2] <= (3, 12), True, f"{sys.version.split()[0]} at {sys.executable}",
        "uv downloads Python 3.11 into .uv_python", "~30 MB")
    uv = uv_hint or shutil.which("uv") or str(dest / "runtime" / "uv" / ("uv.exe" if WIN else "uv"))
    add("uv (Astral)", Path(uv).exists() or bool(shutil.which("uv")), True, uv, "install.ps1 puts uv into runtime\\uv", "~20 MB")
    vpy = venv_python(dest)
    add("Project environment (.venv311)", vpy.exists(), True, str(vpy.parent.parent), "setup.bat creates it with uv", "")
    try:
        import tkinter  # noqa: F401
        tk_ok = True
    except Exception:
        tk_ok = False
    add("Tk (window toolkit)", tk_ok or not WIN, True, "ships with python.org / uv Pythons", "uv's Python includes it", "")
    ff, fp = find_ffmpeg(dest, "ffmpeg"), find_ffmpeg(dest, "ffprobe")
    add("FFmpeg", ff, True, ff or "not found", "download the 'essentials' build into runtime\\ffmpeg", "~100 MB")
    add("FFprobe", fp, True, fp or "not found", "comes with FFmpeg", "")
    for mod, dist in REQUIRED_MODULES:
        ok = vpy.exists() and module_ok(vpy, mod)
        add(f"Python package: {dist}", ok, True, "in .venv311" if ok else "not installed", "setup.bat installs it (uv pip)", "")
    for exe in ("yt-dlp", "streamlink"):
        ok = venv_exe(dest, exe).exists()
        add(f"Program: {exe}", ok, exe == "yt-dlp", "in .venv311" if ok else "not installed", "setup.bat installs it (uv pip)", "")
    for mod, label in OPTIONAL_MODULES:
        ok = vpy.exists() and module_ok(vpy, mod)
        add(f"Optional: {label}", ok, False, "in .venv311" if ok else "not installed", "setup.bat tries to install it", "~40 MB" if mod == "mediapipe" else "")
    fm = dest / "models" / "face_landmarker.task"
    ok = fm.exists() and fm.stat().st_size > 1_000_000
    add("Model: face_landmarker.task (MediaPipe)", ok, False, str(fm) if ok else "not downloaded", "downloaded now or on first screenshot job", "3.7 MB")
    br = find_browser()
    add("Browser (Brave / Chrome / Edge)", br, False, br or "none found", "only needed by the 'stream-tap' engine - the direct engine works without", "")
    git = shutil.which("git")
    add("Git", git, False, git or "not found", "only needed to publish or update from GitHub: winget install Git.Git", "")
    try:
        free = shutil.disk_usage(dest if dest.exists() else dest.parent if dest.parent.exists() else Path.cwd()).free / 1e9
    except Exception:
        free = -1
    add("Free disk space on this drive", free < 0 or free >= 3, True, f"{free:.1f} GB free" if free >= 0 else "unknown", "needs about 3 GB (Python, packages, FFmpeg, face model)", "")
    return rows


def print_table(rows: list[dict], title: str) -> list[dict]:
    print("\n" + "=" * 100 + f"\n  {title}\n" + "=" * 100)
    for r in rows:
        mark = "OK      " if r["ok"] else ("MISSING " if r["required"] else "optional")
        print(f"  [{mark}] {r['name']:<46} {r['where'][:60]}")
        if not r["ok"]:
            print(f"             -> {r['todo']}" + (f"  ({r['size']})" if r["size"] else ""))
    missing = [r for r in rows if not r["ok"] and r["required"]]
    opt = [r for r in rows if not r["ok"] and not r["required"]]
    print("-" * 100)
    print(f"  {sum(1 for r in rows if r['ok'])} OK   |   {len(missing)} required item(s) missing   |   {len(opt)} optional item(s) not present")
    print("=" * 100 + "\n")
    return missing


def download(url: str, target: Path, label: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "YouTubeRecorder-installer"})
    t0 = last = time.monotonic()
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            b = r.read(1 << 16)
            if not b:
                break
            f.write(b)
            got += len(b)
            if time.monotonic() - last > 3:
                last = time.monotonic()
                pct = f"{100 * got / total:.0f}%" if total else "?"
                say(f"  {label}: {got / 1048576:.1f} MB of {total / 1048576:.1f} MB ({pct}) - {got / 1048576 / max(1, last - t0):.1f} MB/s")
    if total and got < total:
        raise IOError(f"download incomplete ({got} of {total} bytes)")
    tmp.replace(target)
    say(f"  {label}: finished, {got / 1048576:.1f} MB in {time.monotonic() - t0:.0f}s")


def merge_settings(dest: Path, updates: dict) -> None:
    f = dest / "config" / "settings.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    cur = {}
    if f.exists():
        try:
            cur = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
    for k, v in updates.items():
        cur.setdefault(k, {}).update(v)
    f.write_text(json.dumps(cur, indent=2), encoding="utf-8")


def install_ffmpeg(dest: Path, urls: list[str] = FFMPEG_URLS) -> None:
    say("Installing FFmpeg (+ FFprobe) into runtime\\ffmpeg ...")
    zpath = dest / ".tmp" / "ffmpeg.zip"
    err = None
    for u in urls:
        try:
            say(f"  downloading {u}")
            download(u, zpath, "FFmpeg")
            err = None
            break
        except Exception as e:
            err = e
            say(f"  failed: {e}")
    if err:
        raise RuntimeError(f"FFmpeg download failed: {err}")
    out = dest / "runtime" / "ffmpeg"
    if out.exists():
        shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(out)
    zpath.unlink(missing_ok=True)
    ff, fp = find_ffmpeg(dest, "ffmpeg"), find_ffmpeg(dest, "ffprobe")
    if not ff or not fp:
        raise RuntimeError("the FFmpeg archive did not contain ffmpeg / ffprobe")
    merge_settings(dest, {"paths": {"ffmpeg": ff, "ffprobe": fp}})
    say(f"  FFmpeg ready: {ff}")


def make_shortcut(dest: Path) -> None:
    ps = ("$d=[Environment]::GetFolderPath('Desktop');$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'YouTube Recorder.lnk'));"
          f"$s.TargetPath='{dest / 'Start_YouTubeRecorder.bat'}';$s.WorkingDirectory='{dest}';$s.IconLocation='{dest / 'assets' / 'logo.ico'}';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], check=True)
    say("Desktop shortcut 'YouTube Recorder' created.")


def ask(question: str, auto: bool, default_yes: bool = True) -> bool:
    if auto:
        return default_yes
    a = input(f"{question} [{'Y/n' if default_yes else 'y/N'}] ").strip().lower()
    return default_yes if not a else a.startswith("y")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", default=str(ROOT))
    ap.add_argument("--uv")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    dest = Path(a.dest).resolve()
    say(f"YouTube Recorder requirements scan - folder: {dest}")
    rows = detect(dest, a.uv)
    missing = print_table(rows, "WHAT THIS TOOL NEEDS - AND WHAT IS PRESENT ON THIS PC")
    if a.check or not a.install:
        return 1 if missing else 0
    todo_prog = [r for r in missing if r["name"] in ("FFmpeg", "FFprobe")]
    todo_py = [r for r in rows if not r["ok"] and (r["name"].startswith(("Python package", "Program", "Project env")) or r["name"].startswith("Optional"))]
    if not missing and not todo_py:
        say("Everything required is already installed.")
    elif not ask("Install everything that is missing now? (nothing is installed anywhere else)", a.yes):
        say("Stopped - nothing was installed.")
        return 1
    try:
        if todo_prog:
            install_ffmpeg(dest)
        if todo_py or any(r["name"].startswith("Project env") for r in missing):
            if WIN:
                say("Running setup.bat (creates the Python environment and installs the packages with uv) ...")
                env = dict(os.environ, UV_CACHE_DIR=str(dest / ".uv_cache"), UV_PYTHON_INSTALL_DIR=str(dest / ".uv_python"), PYTHONUTF8="1")
                if a.uv:
                    env["PATH"] = str(Path(a.uv).parent) + os.pathsep + env.get("PATH", "")
                rc = subprocess.run(["cmd", "/c", "setup.bat", "/auto"], cwd=dest, env=env).returncode
                if rc != 0:
                    say("setup.bat reported a problem - see the messages above.")
                    return 2
            else:
                say("(not Windows - run setup.bat on Windows to create the environment)")
        fm = dest / "models" / "face_landmarker.task"
        if not (fm.exists() and fm.stat().st_size > 1_000_000) and ask("Download the 3.7 MB face model now (used by 'Rate faces' in the screenshot finder)?", a.yes):
            try:
                download(FACE_MODEL_URL, fm, "face model")
            except Exception as e:
                say(f"  could not download it now ({e}) - it will be fetched on the first screenshot job instead.")
        if WIN and ask("Create a Desktop shortcut?", a.yes):
            make_shortcut(dest)
    except Exception as e:
        say(f"INSTALL STEP FAILED: {type(e).__name__}: {e}")
        return 2
    rows = detect(dest, a.uv)
    still = print_table(rows, "RESULT AFTER INSTALLING")
    say("All required items are installed." if not still else "Some required items are still missing - see above.")
    print(f"\n  START THE TOOL:  double-click  {dest / 'Start_YouTubeRecorder.bat'}   (or the Desktop shortcut)\n")
    return 1 if still else 0


if __name__ == "__main__":
    sys.exit(main())
