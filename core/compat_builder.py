"""
Final cut for the COMPAT (MediaRecorder) engine. The recording file starts when
the recorder started; wall-clock/media-time samples taken ~4x per second tell
exactly where the requested start time is inside it, and expose any playback
stall that would have frozen the picture inside the wanted range.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Optional

from core.capture_store import CaptureStore
from core.clip_builder import _fnum, _progress_parser, probe
from core.hw_encoder import EncoderChoice
from core.process_utils import run_streamed
from core.record_models import Cancelled, RecordError, RecordJob
from utils.logging_setup import get_logger

logger = get_logger()


def _wall_at(samples: list[tuple[float, float]], media_t: float) -> Optional[float]:
    prev = None
    for mt, wall in samples:
        if mt >= media_t:
            if prev is None:
                return wall - (mt - media_t) * 1000.0
            pm, pw = prev
            if mt == pm:
                return wall
            return pw + (wall - pw) * (media_t - pm) / (mt - pm)
        prev = (mt, wall)
    return None


def build_clip_from_recording(job: RecordJob, store: CaptureStore, out_path: Path, encoder: EncoderChoice,
                              status: Callable[[str], None], progress: Callable[[float, str], None],
                              cancel: threading.Event) -> dict:
    rec = store.rec_path
    if not rec.exists() or rec.stat().st_size == 0:
        raise RecordError("The compat recorder produced no data.", kind="no_data")
    samples = sorted(store.map_samples)
    if len(samples) < 4:
        raise RecordError("Too few media-time samples to locate the start time inside the recording.", kind="no_map")
    start, end = job.start_sec, job.end_sec
    w0 = samples[0][1]
    wall_start = _wall_at(samples, start)
    wall_end = _wall_at(samples, end)
    if wall_start is None or wall_end is None:
        raise RecordError("Recording does not cover the requested range.", kind="coverage")
    # stall check: wall time elapsed must match media time elapsed inside the range
    drift = (wall_end - wall_start) / 1000.0 - (end - start)
    info = {"wall_drift_s": round(drift, 3), "samples": len(samples)}
    if abs(drift) > 0.35:
        raise RecordError(
            f"Playback stalled/buffered inside the wanted range (wall-clock vs video time differ by {drift:.2f}s). "
            f"A frozen picture would be recorded - please retry.", kind="stall_in_range", details=info)
    pr = probe(job.ffprobe, str(rec))
    fstart = _fnum((pr.get("format") or {}).get("start_time"))
    file_t = (wall_start - w0) / 1000.0 + fstart
    status(f"Compat cut: start is {file_t:.3f}s into the recording (clip {job.duration:.2f}s)")
    ext = out_path.suffix.lower()
    acodec = ["-c:a", "aac", "-b:a", "256k"] if ext == ".mp4" else ["-c:a", "libopus", "-b:a", "192k"]
    tail = ["-movflags", "+faststart"] if ext == ".mp4" else []
    cmd = [job.ffmpeg, "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-nostats",
           "-ss", f"{file_t:.6f}", "-i", str(rec), "-t", f"{job.duration:.6f}"] + encoder.args + acodec + tail + [str(out_path)]
    status("ffmpeg: " + " ".join(cmd))
    res = run_streamed(cmd, on_line=_progress_parser(job.duration, progress, "encoding"), stall_timeout=300,
                       cancel_event=cancel, log_prefix="ffmpeg-compat")
    if res.cancelled:
        raise Cancelled()
    if not res.ok:
        raise RecordError(f"ffmpeg failed (code {res.returncode}):\n{res.tail_text(14)}", kind="ffmpeg")
    info.update({"mode": "compat-exact", "encoder": encoder.label, "expected_duration": job.duration,
                 "file_start_s": file_t})
    return info
