"""
Dependency detection for external tools this app relies on:
ffmpeg, ffprobe, streamlink, yt-dlp.

Resolution order for each tool:
1. A user-configured explicit path in settings (config/settings.json).
2. The system PATH (shutil.which).

Never silently downloads binaries from the internet - if something is
missing, the GUI must show clear install instructions instead.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from core.process_utils import run_capture

from utils.logging_setup import get_logger

logger = get_logger()

TOOL_KEYS = ("ffmpeg", "ffprobe", "streamlink", "yt_dlp")

INSTALL_INSTRUCTIONS = {
    "ffmpeg": (
        "FFmpeg was not found.\n"
        "Install with: winget install Gyan.FFmpeg  (or) choco install ffmpeg\n"
        "Or download a build from https://www.gyan.dev/ffmpeg/builds/ and\n"
        "point Settings -> Dependencies -> FFmpeg path at ffmpeg.exe.\n"
        "Keep it on D: drive, e.g. D:\\Tools\\ffmpeg\\bin\\ffmpeg.exe"
    ),
    "ffprobe": (
        "FFprobe was not found. It ships alongside FFmpeg in the same 'bin'\n"
        "folder - if you installed FFmpeg, point Settings -> FFprobe path at\n"
        "the ffprobe.exe next to your ffmpeg.exe."
    ),
    "streamlink": (
        "Streamlink was not found.\n"
        "Install with: uv pip install streamlink  (or) pip install streamlink\n"
        "Or download from https://streamlink.github.io/install.html\n"
        "Then set Settings -> Dependencies -> Streamlink path."
    ),
    "yt_dlp": (
        "yt-dlp was not found.\n"
        "Install with: uv pip install yt-dlp  (or) pip install -U yt-dlp\n"
        "Or download yt-dlp.exe from https://github.com/yt-dlp/yt-dlp/releases\n"
        "Then set Settings -> Dependencies -> yt-dlp path."
    ),
}

_EXE_NAMES = {
    "ffmpeg": "ffmpeg.exe",
    "ffprobe": "ffprobe.exe",
    "streamlink": "streamlink.exe",
    "yt_dlp": "yt-dlp.exe",
}

# streamlink is only used by the LIVE tab, so it must not make the whole app look broken
OPTIONAL_TOOLS = {"streamlink"}

VERSION_TIMEOUT_S = 45  # yt-dlp/streamlink start slowly on Windows (python launcher + antivirus scan)

_version_cache: dict[tuple[str, float], str | None] = {}
_last_report: "DependencyReport | None" = None


@dataclass
class ToolStatus:
    key: str
    found: bool
    path: str | None
    version: str | None = None
    error: str | None = None
    optional: bool = False


@dataclass
class DependencyReport:
    tools: dict = field(default_factory=dict)
    browser_path: str | None = None
    browser_name: str | None = None

    @property
    def all_ok(self) -> bool:
        return all(t.found for t in self.tools.values() if not t.optional)

    def missing(self) -> list[str]:
        return [k for k, t in self.tools.items() if not t.found and not t.optional]

    def missing_optional(self) -> list[str]:
        return [k for k, t in self.tools.items() if not t.found and t.optional]


def _app_venv_scripts() -> list[str]:
    """Tools installed into this app's own uv virtual environment win over random PATH copies."""
    root = Path(__file__).resolve().parent.parent
    out = []
    for name in (".venv311",):  # the launcher-managed uv env only (a stale legacy .venv must not shadow newer tools)
        for sub in ("Scripts", "bin"):
            p = root / name / sub
            if p.is_dir():
                out.append(str(p))
    return out


def _resolve_path(key: str, configured_path: str | None) -> str | None:
    if configured_path:
        p = configured_path.strip('"')
        if shutil.which(p) or (p and os.path.isfile(p)):
            return p
        logger.warning("Configured path for %s does not exist: %s", key, p)
        return None
    exe_name = _EXE_NAMES.get(key, key)
    local = os.pathsep.join(_app_venv_scripts())
    found = None
    if local:
        found = shutil.which(exe_name, path=local) or shutil.which(key, path=local)
    return found or shutil.which(exe_name) or shutil.which(key)


def _get_version(key: str, path: str) -> str | None:
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    ck = (path, mtime)
    if ck in _version_cache:
        return _version_cache[ck]
    ver = None
    try:
        args = [path, "--version"] if key != "ffprobe" else [path, "-version"]
        started = time.monotonic()
        result = run_capture(args, timeout=VERSION_TIMEOUT_S)
        first_line = (result.stdout or result.stderr or "").splitlines()
        ver = first_line[0].strip() if first_line else None
        logger.debug("version check %s took %.1fs", key, time.monotonic() - started)
    except Exception as e:
        logger.warning("Could not get version for %s within %ss: %s", key, VERSION_TIMEOUT_S, e)
    if ver:
        _version_cache[ck] = ver
    return ver


def check_dependencies(settings: dict, force: bool = False) -> DependencyReport:
    """Resolve every tool. Version probes run in PARALLEL and are cached, so this is
    fast after the first call (the old version blocked the GUI for 20-40 s on every click)."""
    global _last_report
    if _last_report is not None and not force:
        return _last_report
    logger.info("Checking dependencies (parallel)...")
    report = DependencyReport()
    configured = settings.get("paths", {})
    resolved = {key: _resolve_path(key, configured.get(key) or None) for key in TOOL_KEYS}

    versions: dict[str, str | None] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_get_version, k, p): k for k, p in resolved.items() if p}
        for fut, k in futs.items():
            try:
                versions[k] = fut.result()
            except Exception as e:
                logger.warning("version probe for %s crashed: %s", k, e)
                versions[k] = None

    for key in TOOL_KEYS:
        path = resolved[key]
        opt = key in OPTIONAL_TOOLS
        if path:
            report.tools[key] = ToolStatus(key=key, found=True, path=path, version=versions.get(key), optional=opt)
            logger.info("  [OK] %-11s -> %s (%s)", key, path, versions.get(key) or "version unknown")
        else:
            report.tools[key] = ToolStatus(key=key, found=False, path=None, optional=opt,
                                           error=INSTALL_INSTRUCTIONS.get(key, f"{key} not found."))
            logger.warning("  [MISSING%s] %s", " (optional)" if opt else "", key)

    from core.browser_session import browser_label, find_browser
    bpath = find_browser((settings.get("record", {}) or {}).get("browser_path", ""))
    report.browser_path = bpath
    report.browser_name = browser_label(bpath) if bpath else None
    if bpath:
        logger.info("  [OK] browser     -> %s (%s)", bpath, report.browser_name)
    else:
        logger.warning("  [MISSING] browser (Brave/Chrome/Edge) - needed for the RECORD tab")
    _last_report = report
    return report


def cached_report() -> "DependencyReport | None":
    return _last_report


def invalidate_cache() -> None:
    global _last_report
    _last_report = None


def detect_hardware_encoders(ffmpeg_path: str) -> list[str]:
    """Return list of usable hardware encoders detected in this ffmpeg build,
    e.g. ['h264_qsv', 'hevc_qsv']. Used only if transcoding is unavoidable -
    stream copy is always preferred."""
    encoders_found = []
    candidates = [
        "h264_qsv", "hevc_qsv", "av1_qsv", "mpeg2_qsv", "vp9_qsv",
        "h264_nvenc", "hevc_nvenc",
        "h264_amf", "hevc_amf",
    ]
    try:
        result = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=15,
        )
        output = result.stdout or ""
        for c in candidates:
            if c in output:
                encoders_found.append(c)
        logger.info("Hardware encoders available: %s", encoders_found or "none")
    except Exception as e:
        logger.warning("Could not detect hardware encoders: %s", e)
    return encoders_found
