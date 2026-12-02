"""
FFmpeg / FFprobe wrapper.

Stream-copy is always preferred over decode->encode: this preserves
original quality and keeps CPU usage low, which matters a lot on the
target machine (Intel i3-5010U, no discrete GPU). Transcoding is only
ever used as a last resort (e.g. MP4 container incompatible with the
source codec), and if it is needed, Intel Quick Sync (h264_qsv/hevc_qsv)
is preferred over software x264/x265.

FFmpeg runs are protected by the same stall-watchdog pattern as
ytdlp_manager.py (see that module's docstring for the incident that
motivated it): if ffmpeg produces no new output for STALL_TIMEOUT_SEC,
it's killed and reported as stalled instead of hanging indefinitely.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from core.process_utils import run_streamed
from utils.logging_setup import get_logger

logger = get_logger()
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ProgressCallback = Callable[[str], None]

MP4_SAFE_VCODECS = {"h264", "hevc", "av1", "mpeg4"}
MP4_SAFE_ACODECS = {"aac", "mp3", "ac3"}

# Local trims work on a small padded file now (tens of seconds, not hours),
# so a real stall here means something is genuinely wrong (e.g. QSV driver
# issue), not just "big file takes a while" - keep this comfortably above
# normal encode-progress-line intervals.
STALL_TIMEOUT_SEC = 120


def trim_local_file(
    ffmpeg_path: str,
    source_path: str,
    start_sec: int,
    end_sec: int,
    output_path: str,
    on_line: Optional[ProgressCallback] = None,
    frame_accurate: bool = True,
    hw_encoder: Optional[str] = None,
) -> tuple[bool, str]:
    """Trim [start,end] out of a locally downloaded file.

    IMPORTANT ACCURACY NOTE: with pure stream copy (-c copy), FFmpeg cannot
    cut mid-GOP, so the result silently snaps to the nearest keyframe and
    can be several seconds longer/shorter than requested - unacceptable
    given accuracy is the top priority for this app. So by default
    (frame_accurate=True) this re-encodes instead: -ss before -i still
    performs the fast demuxer-level seek (so we don't decode the whole
    file from zero), but because the video is then actually decoded and
    re-encoded rather than copied, the output starts and ends at exactly
    the requested timestamps. Quick Sync (hw_encoder) is used when
    available to keep this fast and low-CPU; otherwise a high-quality
    software x264 encode (crf 16, visually lossless) is used. Audio is
    re-encoded too (not stream-copied) since a raw audio copy combined
    with a mid-file cut was observed to desync from the trimmed video
    track - re-encoding audio at a high bitrate keeps both tracks
    sample-accurate at negligible quality cost.

    source_path is now always a small padded file (tens of seconds, from
    ytdlp_manager.download_padded_section), never the full multi-hour
    source, so this re-encode is fast regardless of where in a long
    stream the original clip came from.
    """
    duration = end_sec - start_sec

    if not frame_accurate:
        args = [
            ffmpeg_path, "-y",
            "-ss", str(start_sec),
            "-i", source_path,
            "-t", str(duration),
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            output_path,
        ]
        logger.info("Trimming (fast, keyframe-snapped stream copy): %s", " ".join(args))
        return _run_streamed(args, on_line, stall_timeout=STALL_TIMEOUT_SEC)

    # Two-stage seek: a fast/approximate -ss BEFORE -i skips most of the
    # (now small, padded-only) source file without decoding it, then a
    # precise -ss AFTER -i does the final frame-accurate trim.
    pre_seek = max(0, start_sec - 30)
    residual_seek = start_sec - pre_seek

    vcodec = hw_encoder if hw_encoder else "libx264"
    args = [
        ffmpeg_path, "-y",
        "-ss", str(pre_seek),
        "-i", source_path,
        "-ss", str(residual_seek),
        "-t", str(duration),
        "-c:v", vcodec,
        "-c:a", "aac", "-b:a", "256k",
    ]
    if vcodec == "libx264":
        args += ["-preset", "medium", "-crf", "16"]
    elif vcodec.endswith("_qsv"):
        args += ["-global_quality", "16", "-look_ahead", "1"]
    args.append(output_path)
    logger.info("Trimming (frame-accurate re-encode, vcodec=%s): %s", vcodec, " ".join(args))
    return _run_streamed(args, on_line, stall_timeout=STALL_TIMEOUT_SEC)


def remux(ffmpeg_path: str, source_path: str, output_path: str,
          on_line: Optional[ProgressCallback] = None) -> tuple[bool, str]:
    """Container remux only (e.g. MKV -> MP4) without re-encoding."""
    args = [ffmpeg_path, "-y", "-i", source_path, "-c", "copy", output_path]
    logger.info("Remuxing (no re-encode): %s", " ".join(args))
    return _run_streamed(args, on_line, stall_timeout=STALL_TIMEOUT_SEC)


def transcode_for_compatibility(
    ffmpeg_path: str,
    source_path: str,
    output_path: str,
    hw_encoder: Optional[str] = None,
    on_line: Optional[ProgressCallback] = None,
) -> tuple[bool, str]:
    """Last-resort re-encode, only used when remux/copy is impossible
    (e.g. incompatible codec/container combination). Prefers QSV hardware
    encoding when available to keep CPU load down."""
    vcodec = hw_encoder if hw_encoder else "libx264"
    args = [
        ffmpeg_path, "-y", "-i", source_path,
        "-c:v", vcodec, "-c:a", "aac",
    ]
    if vcodec == "libx264":
        args += ["-preset", "veryfast", "-crf", "18"]
    args.append(output_path)
    logger.warning("Falling back to transcode (stream copy not possible): %s", " ".join(args))
    return _run_streamed(args, on_line, stall_timeout=STALL_TIMEOUT_SEC)


def build_live_record_command(
    ffmpeg_path: str,
    input_source: str,
    output_path: str,
    duration_seconds: Optional[int] = None,
) -> list[str]:
    """Build the ffmpeg command that reads a piped/URL stream from Streamlink
    and writes it to disk with stream copy. `input_source` is either a path
    (named pipe / stdin '-') or a direct stream URL."""
    args = [
        ffmpeg_path, "-y",
        "-hide_banner",
        "-i", input_source,
        "-c", "copy",
    ]
    if duration_seconds:
        args += ["-t", str(duration_seconds)]
    args += ["-avoid_negative_ts", "make_zero", output_path]
    return args


def _run_streamed(
    args: list[str],
    on_line: Optional[ProgressCallback],
    stall_timeout: Optional[int] = None,
) -> tuple[bool, str]:
    """Run ffmpeg streaming its output; whole process tree is killed on a stall."""
    res = run_streamed(args, on_line=on_line, stall_timeout=stall_timeout, log_prefix="ffmpeg")
    if res.start_error:
        return False, res.start_error
    return res.ok, res.tail_text(10)


def probe_codecs_for_container(ffprobe_path: str, file_path: str) -> tuple[Optional[str], Optional[str]]:
    """Return (video_codec, audio_codec) for a local file."""
    import json
    args = [
        ffprobe_path, "-v", "quiet", "-print_format", "json",
        "-show_streams", file_path,
    ]
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=30,
                                 creationflags=CREATE_NO_WINDOW)
        data = json.loads(result.stdout)
        vcodec = acodec = None
        for s in data.get("streams", []):
            if s.get("codec_type") == "video" and not vcodec:
                vcodec = s.get("codec_name")
            elif s.get("codec_type") == "audio" and not acodec:
                acodec = s.get("codec_name")
        return vcodec, acodec
    except Exception as e:
        logger.warning("Could not probe codecs: %s", e)
        return None, None


def is_mp4_compatible(vcodec: Optional[str], acodec: Optional[str]) -> bool:
    return (vcodec in MP4_SAFE_VCODECS) and (acodec in MP4_SAFE_ACODECS or acodec is None)
