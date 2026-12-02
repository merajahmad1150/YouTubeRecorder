"""
Validates a finished download/recording using FFprobe. A successful process
exit from yt-dlp/streamlink/ffmpeg is never treated as proof of a good file -
this module is the actual source of truth for "did we get a real, playable
clip of the right length".
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from utils.logging_setup import get_logger

logger = get_logger()
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ValidationResult:
    ok: bool
    file_path: str
    file_size_bytes: int = 0
    duration_seconds: float = 0.0
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    has_video: bool = False
    has_audio: bool = False
    reasons: list[str] | None = None


def validate_clip(
    ffprobe_path: str,
    file_path: str,
    expected_duration_seconds: Optional[float] = None,
    tolerance_seconds: float = 2.0,
) -> ValidationResult:
    p = Path(file_path)
    reasons: list[str] = []

    if not p.exists():
        return ValidationResult(ok=False, file_path=file_path, reasons=["File does not exist"])

    size = p.stat().st_size
    if size <= 0:
        return ValidationResult(ok=False, file_path=file_path, file_size_bytes=0,
                                 reasons=["File size is 0 bytes"])

    args = [
        ffprobe_path, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", str(p),
    ]
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=60,
                                 creationflags=CREATE_NO_WINDOW)
        data = json.loads(result.stdout)
    except Exception as e:
        logger.error("FFprobe failed on %s: %s", p, e)
        return ValidationResult(ok=False, file_path=file_path, file_size_bytes=size,
                                 reasons=[f"FFprobe could not read the file (likely corrupt): {e}"])

    fmt = data.get("format", {})
    streams = data.get("streams", [])
    duration = float(fmt.get("duration") or 0.0)

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if not video_stream:
        reasons.append("No video stream found")
    if not audio_stream:
        reasons.append("No audio stream found (may be intentional for audio-only clips)")

    if expected_duration_seconds is not None:
        diff = abs(duration - expected_duration_seconds)
        if diff > tolerance_seconds:
            reasons.append(
                f"Duration mismatch: expected ~{expected_duration_seconds:.1f}s, "
                f"got {duration:.1f}s (diff {diff:.1f}s)"
            )

    fps = None
    if video_stream and video_stream.get("avg_frame_rate") and video_stream["avg_frame_rate"] != "0/0":
        try:
            num, den = video_stream["avg_frame_rate"].split("/")
            fps = float(num) / float(den) if float(den) != 0 else None
        except Exception:
            fps = None

    ok = bool(video_stream) and duration > 0 and (
        expected_duration_seconds is None or abs(duration - expected_duration_seconds) <= tolerance_seconds
    )

    vr = ValidationResult(
        ok=ok,
        file_path=str(p),
        file_size_bytes=size,
        duration_seconds=duration,
        width=video_stream.get("width") if video_stream else None,
        height=video_stream.get("height") if video_stream else None,
        fps=fps,
        video_codec=video_stream.get("codec_name") if video_stream else None,
        audio_codec=audio_stream.get("codec_name") if audio_stream else None,
        has_video=bool(video_stream),
        has_audio=bool(audio_stream),
        reasons=reasons or None,
    )
    logger.info(
        "Validation %s for %s: duration=%.1fs size=%.2fMB res=%sx%s fps=%s vcodec=%s acodec=%s%s",
        "PASSED" if ok else "FAILED", p.name, duration, size / 1_048_576,
        vr.width, vr.height, f"{fps:.2f}" if fps else "?", vr.video_codec, vr.audio_codec,
        f" | reasons: {reasons}" if reasons else "",
    )
    return vr
