"""
Streamlink wrapper for LIVE stream capture. This is intentionally kept
separate from ytdlp_manager.py - archived-video extraction and live
capture are different technical problems (see project README, section
"design rule") and are never solved through the same code path.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import Optional

from utils.logging_setup import get_logger

logger = get_logger()
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

QUALITY_ORDER = [
    "2160p60", "2160p", "1440p60", "1440p", "1080p60", "1080p",
    "720p60", "720p", "480p", "360p", "worst",
]


@dataclass
class LiveStreamInfo:
    is_live: bool
    title: Optional[str] = None
    available_qualities: list = field(default_factory=list)
    error: Optional[str] = None


def check_live_status(streamlink_path: str, url: str, timeout: int = 30) -> LiveStreamInfo:
    """Ask Streamlink what's available right now. Returns is_live=False (not
    an exception) when the channel simply isn't streaming yet, so this can
    be polled in a loop."""
    args = [streamlink_path, "--json", "--stream-timeout", "15", url]
    logger.debug("Checking live status: %s", " ".join(args))
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        return LiveStreamInfo(is_live=False, error="Timed out checking stream status")

    if not result.stdout.strip():
        return LiveStreamInfo(is_live=False, error=(result.stderr or "No output from Streamlink").strip()[:300])

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return LiveStreamInfo(is_live=False, error="Stream not live yet.")

    if "error" in data:
        return LiveStreamInfo(is_live=False, error=str(data["error"]))

    streams = data.get("streams") or {}
    if not streams:
        return LiveStreamInfo(is_live=False, error="Stream not live yet.")

    qualities = [q for q in QUALITY_ORDER if q in streams] or list(streams.keys())
    title = None
    metadata = data.get("metadata") or {}
    if isinstance(metadata, dict):
        title = metadata.get("title")

    return LiveStreamInfo(is_live=True, title=title, available_qualities=qualities)


def resolve_quality_selector(requested: str, available: list[str]) -> str:
    if not requested or requested == "Best Available":
        return "best"
    if requested in available:
        return requested
    # graceful fallback to nearest available quality, then "best"
    for q in QUALITY_ORDER:
        if q in available:
            logger.warning("Requested quality '%s' unavailable, falling back to '%s'", requested, q)
            return q
    return "best"


def build_streamlink_stdout_command(streamlink_path: str, url: str, quality_selector: str,
                                     retry_streams: int = 5, retry_delay: int = 2) -> list[str]:
    """Build a command that streams the selected quality to stdout, so it can
    be piped straight into FFmpeg for stream-copy recording."""
    return [
        streamlink_path,
        url,
        quality_selector,
        "-O",  # write to stdout
        "--retry-streams", str(retry_delay),
        "--retry-max", str(retry_streams),
        "--stream-segment-threads", "3",
        "--hls-live-edge", "3",
    ]
