"""Plain data containers shared by the record engines, assembler and GUI."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

StatusCb = Callable[[str], None]
ProgressCb = Callable[[float, str], None]  # fraction 0..1, label


class RecordError(RuntimeError):
    """Raised by engines. `kind` lets the orchestrator decide about fallbacks."""

    def __init__(self, message: str, kind: str = "error", details: Optional[dict] = None):
        super().__init__(message)
        self.kind = kind
        self.details = details or {}


@dataclass
class RecordJob:
    url: str
    start_sec: float
    end_sec: float
    output_dir: str
    title: str = "video"
    quality_height: int = 0            # 0 = best available
    codec_mode: str = "auto"           # auto | h264 | vp9 | any
    engine: str = "auto"               # auto | tap | capture
    output_format: str = "MKV"         # MKV | MP4
    cut_mode: str = "exact"            # exact | copy
    filename_prefix: str = ""
    pad_before: float = 12.0
    pad_after: float = 6.0
    capture_speed: float = 1.0
    keep_temp: bool = False
    verify_decode: bool = True
    page_url_override: Optional[str] = None   # used by the offline self-test
    browser_extra_args: tuple = ()
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    browser_path: str = ""
    x264_preset: str = "medium"
    hw_preference: str = "auto"        # auto | none | qsv | nvenc | amf
    keep_browser_open: bool = False
    yt_dlp: str = ""                    # path to yt-dlp (direct engine reads stream URLs with it)
    window_mode: str = "hidden"        # hidden (headless) | offscreen | visible - for the browser engines
    direct_override: Optional[dict] = None   # self-test: {'video': fmt, 'audio': fmt} instead of asking yt-dlp
    formats_override: Optional[list] = None  # stream list already read by CHECK VIDEO (saves a second yt-dlp call)
    custom_name: str = ""              # the file name the user typed (no extension)
    min_height: int = 1080             # never smaller than this (SETTINGS -> Never go below)
    min_height_strict: bool = True     # True = refuse when the video itself is smaller
    dry_run: bool = False              # SIMULATE: plan everything, download/encode nothing

    @property
    def duration(self) -> float:
        return self.end_sec - self.start_sec


@dataclass
class RecordResult:
    success: bool
    output_path: Optional[str] = None
    report_path: Optional[str] = None
    engine_used: Optional[str] = None
    error: Optional[str] = None
    report: dict = field(default_factory=dict)


def extract_video_id(url: str) -> str:
    """Accepts watch?v=, /live/, /shorts/, /embed/, youtu.be/ and a bare 11-char id."""
    u = url.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", u):
        return u
    p = urlparse(u)
    host = (p.netloc or "").lower()
    if "youtu.be" in host:
        vid = p.path.strip("/").split("/")[0]
        if vid:
            return vid
    q = parse_qs(p.query)
    if "v" in q and q["v"]:
        return q["v"][0]
    m = re.search(r"/(?:live|shorts|embed|v)/([A-Za-z0-9_-]{11})", p.path)
    if m:
        return m.group(1)
    raise ValueError(f"Could not find a YouTube video id in: {url}")


def watch_url(video_id: str, start_sec: float = 0) -> str:
    return f"https://www.youtube.com/watch?v={video_id}&t={int(max(0, start_sec))}s"


class Cancelled(RecordError):
    def __init__(self):
        super().__init__("Cancelled by user", kind="cancelled")


@dataclass
class ShotJob:
    """Find the best screenshots in [start, end] of a video (v2.2)."""
    url: str
    start_sec: float
    end_sec: float
    output_dir: str
    name: str = ""                     # folder / file name prefix typed by the user
    title: str = "video"
    quality_height: int = 0            # 0 = best available
    codec_mode: str = "h264"           # screenshots: H.264 decodes fastest on this laptop; 'auto'/'vp9'/'any' also work
    min_count: int = 3
    max_count: int = 12
    crop: Optional[tuple] = None       # (x, y, w, h) in SOURCE pixels, None = whole frame
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    yt_dlp: str = ""
    keep_temp: bool = False
    formats_override: Optional[list] = None
    direct_override: Optional[dict] = None
    min_height: int = 1080
    min_height_strict: bool = True
    use_faces: bool = True             # rate faces (eyes open, expression, looking at the camera, sharp face)
    prefer_faces: bool = True          # frames with a good face rank above equally good frames without people
    models_dir: str = ""
    max_scan_frames: int = 4500        # longer ranges are scanned with a larger step instead of every frame
    pad_before: float = 6.0
    pad_after: float = 6.0

    @property
    def duration(self) -> float:
        return self.end_sec - self.start_sec


@dataclass
class ShotResult:
    success: bool
    folder: Optional[str] = None
    files: list = field(default_factory=list)       # [{'path','time','score','sharp','motion'}]
    report_path: Optional[str] = None
    error: Optional[str] = None
    warnings: list = field(default_factory=list)
