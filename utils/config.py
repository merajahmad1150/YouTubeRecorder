"""
Persistent settings, stored as JSON next to the application (config/settings.json).

Everything defaults to living under the app's own folder (which the user
keeps at D:\\Tools\\YouTubeRecorder\\), so nothing scatters onto other drives
and C: stays untouched, per user preference.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = APP_ROOT / "config"
CONFIG_DIR.mkdir(exist_ok=True)
SETTINGS_PATH = CONFIG_DIR / "settings.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "paths": {
        "ffmpeg": "",       # blank = search PATH automatically
        "ffprobe": "",
        "streamlink": "",
        "yt_dlp": "",
    },
    "recording": {
        "default_quality": "Best Available",
        "default_format": "MKV",
        "output_directory": str(APP_ROOT / "recordings"),
        "filename_prefix": "",
        "retry_attempts": 5,
        "retry_delay_seconds": 10,
        "auto_reconnect": True,
        "auto_resume": True,
    },
    "record": {
        "browser_path": "",              # blank = auto-detect Brave / Chrome / Edge (also scans D:\\Apps and D:\\Tools)
        "min_height": 1080,              # the picture is never allowed to be smaller than this (pixels of height)
        "min_height_strict": True,       # True = refuse when the video has nothing that tall; False = only warn
        "default_engine": "auto",        # auto | direct | tap | capture
        "window_mode": "hidden",         # browser engines only: hidden | offscreen | visible
        "default_codec": "auto",         # auto | h264 | vp9 | any
        "default_cut_mode": "exact",     # exact | copy
        "default_format": "MKV",
        "capture_speed": 1.0,
        "pad_before": 12,
        "pad_after": 6,
        "verify_decode": True,
        "keep_browser_open": False,
        "keep_temp": False,
        "x264_preset": "medium",
        "output_directory": str(APP_ROOT / "recordings"),
    },
    "shots": {
        "min_count": 3,
        "max_count": 12,
        "use_faces": True,               # rate faces with the MediaPipe face model
        "prefer_faces": True,            # people with open eyes / natural expression rank first
        "output_directory": "",          # blank = same folder as the recordings
    },
    "ui": {
        "show_log": True,                # hide the log panel from SETTINGS if you need more room
        "log_height": 9,
    },
    "startup": {
        "ask_mode": True,                # ask at start: GUI only, or GUI + web page on the Wi-Fi
        "default_mode": "gui",           # gui | lan
        "lan_port": 8765,
    },
    "advanced": {
        "network_buffer_mb": 16,
        "segment_duration_seconds": 0,   # 0 = single continuous file
        "keep_temp_files": False,
        "hardware_acceleration": "auto",  # auto | none | qsv | nvenc | amf
        "live_poll_interval_seconds": 10,
        "stream_check_grace_seconds": 5,
    },
    "logging": {
        "verbose_subprocess_output": True,
    },
}


def _deep_merge(base: dict, overrides: dict) -> dict:
    merged = dict(base)
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def load_settings() -> dict[str, Any]:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                user_settings = json.load(f)
            return _deep_merge(DEFAULT_SETTINGS, user_settings)
        except (json.JSONDecodeError, OSError):
            # Corrupt settings file - fall back to defaults rather than crash.
            return json.loads(json.dumps(DEFAULT_SETTINGS))
    return json.loads(json.dumps(DEFAULT_SETTINGS))


def save_settings(settings: dict[str, Any]) -> None:
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=True)
