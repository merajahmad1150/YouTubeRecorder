"""
Frame preview for the timeline (v2.2): shows ANY frame of a YouTube video without downloading the video.

Only the one small segment (about 2-5 s, <1 MB) that holds the wanted moment is fetched with the direct engine's
Range requests, cached on disk, and the exact frame is decoded from it. Arrow keys in the GUI step ONE frame
(t -/+ one frame period); the frame time that was really decoded is always returned so stepping never skips or repeats.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Callable, Optional

from core import direct_engine
from core.process_utils import run_capture
from core.record_models import RecordError
from utils.logging_setup import get_logger

logger = get_logger()
_SHOWINFO = re.compile(r"pts_time:\s*(-?[\d.]+)")


class FramePeeker:
    def __init__(self, ffmpeg: str, formats: list, quality_height: int, codec_mode: str, work_dir: Path,
                 status: Callable[[str], None] = lambda m: None, cancel: Optional[threading.Event] = None,
                 yt_dlp: str = "", url: str = "", min_height: int = 0, min_strict: bool = True):
        self.ffmpeg = ffmpeg
        self.work = Path(work_dir)
        self.work.mkdir(parents=True, exist_ok=True)
        self.status = status
        self.cancel = cancel or threading.Event()
        self.yt_dlp, self.url = yt_dlp, url
        self.formats = formats
        self.vfmt, _a, self.notes = direct_engine.pick_formats(formats, quality_height, codec_mode, min_height, min_strict)
        self.fps = float(self.vfmt.get("fps") or 30.0)
        self.width, self.height = int(self.vfmt.get("width") or 0), int(self.vfmt.get("height") or 0)
        self.idx = None
        self.init = b""
        self._cache: dict[int, Path] = {}
        self._lock = threading.Lock()

    def open(self) -> None:
        with self._lock:
            if self.idx is None:
                self.idx, self.init, _ = direct_engine._load_index(self.vfmt, self.cancel, self.status, "video")
                self.duration = self.idx.segments[-1].end if self.idx.segments else 0.0
                self.status(f"Preview ready: {self.width}x{self.height} @ {self.fps:g} fps, {len(self.idx.segments)} segments")

    def _segment_file(self, i: int) -> Path:
        if i in self._cache and self._cache[i].exists():
            return self._cache[i]
        seg = self.idx.segments[i]
        data, _ = direct_engine.fetch_range(self.vfmt, seg.offset, seg.offset + seg.size - 1, self.cancel)
        path = self.work / f"peek_{i}.mp4"
        path.write_bytes(self.init + data)
        self._cache[i] = path
        for old in list(self._cache)[:-10]:           # keep the last 10 segments only
            try:
                self._cache.pop(old).unlink(missing_ok=True)
            except Exception:
                pass
        return path

    def frame(self, t: float, out_png: Path, out_width: int = 720) -> tuple[Path, float]:
        """First frame at-or-after time t (media seconds). Returns (png, exact_frame_time)."""
        self.open()
        segs = self.idx.segments
        t = max(segs[0].start, min(t, segs[-1].end - 0.5 / self.fps))
        i = max(k for k, s in enumerate(segs) if s.start <= t + 1e-6)
        # a segment's real first frame can sit a hair before its index time (and the previous segment's last frames just
        # after it), so a request right at a boundary also looks in the previous segment first
        order = ([i - 1] if i > 0 and t - segs[i].start < 0.5 else []) + [i, i + 1]
        for ii in order:
            if ii >= len(segs):
                break
            f = self._segment_file(ii)
            vf = f"select='gte(t,{t - 1e-4:.4f})',showinfo,scale={out_width}:-2:flags=bicubic"
            r = run_capture([self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "info", "-copyts", "-i", str(f), "-an", "-vf", vf,
                             "-frames:v", "1", "-fps_mode", "passthrough", str(out_png)], timeout=120)
            m = _SHOWINFO.search(r.stderr or "")
            if r.returncode == 0 and m and out_png.exists():
                return out_png, float(m.group(1))
            # nothing at/after t inside this segment -> try the next one
        raise RecordError(f"Could not decode a frame at {t:.2f}s.", kind="ffmpeg")

    def step(self, t_now: float, frames: int, out_png: Path, out_width: int = 720) -> tuple[Path, float]:
        """Move `frames` frames (negative = back) from the frame that is at t_now.
        Asking for 'first frame at or after (wanted - half a frame)' lands exactly on the wanted frame."""
        period = 1.0 / self.fps
        return self.frame(t_now + frames * period - 0.5 * period, out_png, out_width)
