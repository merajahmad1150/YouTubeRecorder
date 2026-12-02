"""
Launches a dedicated Chromium-family browser (Brave / Chrome / Edge) with its
own profile folder (on D:, next to the app) and attaches via CDP.

The profile persists, so you sign in to YouTube ONCE (button "Sign-in browser")
and every later recording reuses that login: fewer bot checks, no ads for
Premium accounts, age-restricted videos work.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.cdp_client import CdpClient
from core.process_utils import kill_process_tree, popen_flags
from utils.config import APP_ROOT, CONFIG_DIR
from utils.logging_setup import get_logger

logger = get_logger()

PROFILE_DIR = APP_ROOT / "browser_profile"


class BrowserError(RuntimeError):
    pass


_ACTIVE: "set[BrowserSession]" = set()


def stop_all_sessions() -> None:
    """Called on exit / Ctrl+C so no recorder browser is ever left running."""
    for s in list(_ACTIVE):
        try:
            s.stop()
        except Exception:
            pass


def _windows_candidates() -> list[str]:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    la = os.environ.get("LOCALAPPDATA", "")
    cands = [
        rf"{pf}\BraveSoftware\Brave-Browser\Application\brave.exe",
        rf"{pf86}\BraveSoftware\Brave-Browser\Application\brave.exe",
        rf"{la}\BraveSoftware\Brave-Browser\Application\brave.exe",
        rf"{pf}\Google\Chrome\Application\chrome.exe",
        rf"{pf86}\Google\Chrome\Application\chrome.exe",
        rf"{la}\Google\Chrome\Application\chrome.exe",
        rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
        rf"{pf}\Microsoft\Edge\Application\msedge.exe",
    ]
    # Portable installs on D: (user keeps apps under D:\Apps and D:\Tools)
    for root in (r"D:\Apps", r"D:\Tools"):
        cands += _scan_for(root, ("brave.exe", "chrome.exe", "msedge.exe"), max_depth=4)
    return cands


def _scan_for(root: str, names: tuple[str, ...], max_depth: int) -> list[str]:
    found: list[str] = []
    base = Path(root)
    if not base.is_dir():
        return found
    base_depth = len(base.parts)
    try:
        for dirpath, dirnames, filenames in os.walk(base):
            depth = len(Path(dirpath).parts) - base_depth
            if depth >= max_depth:
                dirnames[:] = []
            skip = {"node_modules", ".venv", ".venv311", "__pycache__", "site-packages", "lib", "scripts", "include",
                    "browser_profile", ".uv_cache", ".uv_python", "$recycle.bin", "system volume information", "recordings"}
            dirnames[:] = [d for d in dirnames if d.lower() not in skip and not d.lower().startswith(("python", "ffmpeg", "node"))]
            for n in names:
                if n in filenames:
                    found.append(str(Path(dirpath) / n))
    except Exception as e:
        logger.debug("scan for browsers under %s failed: %s", root, e)
    return found


_CACHE = CONFIG_DIR / "browser_cache.json"


def find_browser(configured: str = "") -> Optional[str]:
    """Explicit setting first, then the remembered location, then well-known install paths and a
    shallow scan of D:\\Apps / D:\\Tools (that scan took 11 s on the first run, so the result is cached)."""
    if configured:
        p = configured.strip().strip('"')
        if os.path.isfile(p):
            return p
        logger.warning("Configured browser path does not exist: %s", p)
    try:
        cached = json.loads(_CACHE.read_text(encoding="utf-8")).get("path")
        if cached and os.path.isfile(cached):
            return cached
    except Exception:
        pass
    cands = _windows_candidates() if os.name == "nt" else []
    for name in ("brave", "brave-browser", "google-chrome", "chromium", "chromium-browser", "msedge"):
        w = shutil.which(name)
        if w:
            cands.append(w)
    for c in cands:
        if c and os.path.isfile(c):
            try:
                _CACHE.write_text(json.dumps({"path": c}), encoding="utf-8")
            except Exception:
                pass
            return c
    return None


def browser_label(path: str) -> str:
    low = path.lower()
    for key, label in (("brave", "Brave"), ("msedge", "Microsoft Edge"), ("chrome", "Google Chrome"), ("chromium", "Chromium")):
        if key in low:
            return label
    return Path(path).name


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http_json(url: str, timeout: float = 3.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


@dataclass
class BrowserOptions:
    path: str
    profile_dir: Path = PROFILE_DIR
    window_size: str = "1280,800"
    mute: bool = True
    extra_args: tuple = ()
    start_url: str = "about:blank"
    window_mode: str = "visible"     # hidden (headless=new) | offscreen (real window parked off-screen) | visible


class BrowserSession:
    """Owns one browser process + one CDP connection to its first page."""

    def __init__(self, opts: BrowserOptions):
        self.opts = opts
        self.proc: Optional[subprocess.Popen] = None
        self.port = 0
        self.cdp: Optional[CdpClient] = None
        self.user_agent = ""

    def start(self, timeout: float = 60.0) -> CdpClient:
        self.opts.profile_dir.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        args = [
            self.opts.path,
            f"--remote-debugging-port={self.port}",
            "--remote-debugging-address=127.0.0.1",
            "--remote-allow-origins=*",
            f"--user-data-dir={self.opts.profile_dir}",
            "--no-first-run", "--no-default-browser-check",
            "--autoplay-policy=no-user-gesture-required",
            # keep playing/fetching even when the window is covered by other windows
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-features=CalculateNativeWinOcclusion,Translate,MediaRouter",
            f"--window-size={self.opts.window_size}",
        ]
        mode = self.opts.window_mode
        if mode == "hidden":
            # new headless = the real browser engine without a window (same codecs/MSE as the normal browser)
            args += ["--headless=new", "--hide-scrollbars"]
        elif mode == "offscreen":
            args += ["--window-position=-32000,-32000"]
        if self.opts.mute:
            args.append("--mute-audio")
        args += list(self.opts.extra_args)
        args.append(self.opts.start_url)
        logger.info("Launching browser: %s", " ".join(args))
        try:
            self.proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, **popen_flags(),
            )
        except Exception as e:
            raise BrowserError(f"Could not start the browser ({self.opts.path}): {e}")

        deadline = time.monotonic() + timeout
        last_err = ""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise BrowserError(
                    f"The browser exited immediately (code {self.proc.returncode}). Usually the recorder "
                    f"profile is still open in another window - close that window and try again.\n"
                    f"Profile: {self.opts.profile_dir}")
            try:
                ver = _http_json(f"http://127.0.0.1:{self.port}/json/version")
                self.user_agent = ver.get("User-Agent", "")
                logger.info("Browser ready: %s (debug port %d, window mode %s)", ver.get("Browser"), self.port, mode)
                break
            except Exception as e:
                last_err = str(e)
                time.sleep(0.4)
        else:
            self.stop()
            raise BrowserError(f"Browser did not open its debug port within {timeout:.0f}s ({last_err})")

        ws_url = None
        for _ in range(40):
            try:
                targets = _http_json(f"http://127.0.0.1:{self.port}/json/list")
                pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                pass
            time.sleep(0.3)
        if not ws_url:
            self.stop()
            raise BrowserError("Browser started but no page target was found.")
        self.cdp = CdpClient(ws_url, name="page")
        _ACTIVE.add(self)
        return self.cdp

    def stop(self):
        if self.cdp:
            try:
                self.cdp.close()
            except Exception:
                pass
            self.cdp = None
        if self.proc is not None:
            kill_process_tree(self.proc)
            self.proc = None
        _ACTIVE.discard(self)
        logger.info("Browser closed.")


def open_signin_browser(path: str, profile_dir: Path = PROFILE_DIR) -> subprocess.Popen:
    """Plain (no debug port) window using the recorder profile, for one-time sign-in."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    args = [path, f"--user-data-dir={profile_dir}", "--no-first-run", "--no-default-browser-check",
            "https://accounts.google.com/ServiceLogin?service=youtube&continue=https://www.youtube.com/"]
    logger.info("Opening sign-in browser: %s", " ".join(args))
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
