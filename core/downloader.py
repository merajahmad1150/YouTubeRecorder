"""
Orchestrates the ARCHIVED VIDEO workflow end-to-end:

  yt-dlp metadata -> Method 1: padded --download-sections (~45s pad each
                       side, "web" then "tv" player client, stall-watchdog
                       protected - see ytdlp_manager.py docstring)
                       -> local FFmpeg frame-accurate trim to the EXACT
                          [start,end] (QSV when available)
                            -> FFprobe validate
                                 -> OK: done
                                 -> FAIL: clean up, report clearly

This never downloads the full source video. If Method 1 cannot get even
the small padded window (both player clients stall or fail), the run ends
with a clear error instead of silently falling back to a multi-hour full
download - see incident notes in ytdlp_manager.py for why that fallback
was removed.

Never leaves a corrupt/partial file behind under the final output name.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core import dependencies, ffmpeg_manager, ytdlp_manager
from core.validator import ValidationResult, validate_clip
from utils.disk import check_disk_space, check_output_writable
from utils.filenames import build_output_filename, sanitize_filename
from utils.logging_setup import get_logger
from utils.timestamps import format_timestamp

logger = get_logger()

StatusCallback = Callable[[str], None]


@dataclass
class DownloadResult:
    success: bool
    output_path: Optional[str] = None
    method_used: Optional[str] = None
    validation: Optional[ValidationResult] = None
    error: Optional[str] = None


def download_clip(
    tools: dict,               # {"ffmpeg":..., "ffprobe":..., "yt_dlp":...}
    url: str,
    title: str,
    start_sec: int,
    end_sec: int,
    quality_label: str,
    output_format: str,        # MKV / MP4 / TS
    output_dir: str,
    filename_prefix: str,
    on_status: Optional[StatusCallback] = None,
    on_line: Optional[StatusCallback] = None,
    keep_temp_files: bool = False,
    hardware_acceleration: str = "auto",
) -> DownloadResult:

    def status(msg: str):
        logger.info(msg)
        if on_status:
            on_status(msg)

    duration = end_sec - start_sec
    padded_duration = duration + (2 * ytdlp_manager.SECTION_PADDING_SEC)
    status(f"Checking output folder and disk space for a ~{duration}s clip "
           f"(will only ever fetch a ~{padded_duration}s padded window, never the full source)...")

    writable, msg = check_output_writable(output_dir)
    if not writable:
        return DownloadResult(success=False, error=msg)

    # Disk estimate is based on the padded window, not the full source -
    # matches what Method 1 actually downloads now.
    disk = check_disk_space(output_dir, quality_label, padded_duration)
    status(disk.message)
    if not disk.ok:
        return DownloadResult(success=False, error=disk.message)

    ext = "mkv" if output_format.upper() != "TS" else "ts"
    final_name = build_output_filename(
        title, format_timestamp(start_sec), format_timestamp(end_sec), ext, filename_prefix,
    )
    final_path = str(Path(output_dir) / final_name)
    expected_duration = float(duration)

    with tempfile.TemporaryDirectory(prefix="ytr_", dir=str(Path(output_dir))) as tmpdir:
        # ---------- Method 1: padded section download ----------
        status("Extraction method: Padded section download (Method 1)")
        padded_template = str(Path(tmpdir) / "padded.%(ext)s")
        ok, log_tail, padded_start = ytdlp_manager.download_padded_section(
            tools["yt_dlp"], url, start_sec, end_sec, quality_label, padded_template, on_line,
        )
        padded_file = _find_produced_file(tmpdir, "padded")

        if not ok or not padded_file:
            reason = (
                "Could not fetch even the small padded window for this clip.\n"
                "Tried yt-dlp's default client, then 'tv', then 'web' - all "
                "either stalled or were rejected by YouTube for this video/offset.\n"
                "This run did NOT fall back to downloading the full source - "
                "that fallback was removed because it silently violated the "
                "'never download the full 7+ hour stream' requirement and "
                "masked real failures as multi-hour hangs.\n"
                f"Last yt-dlp output:\n{log_tail}"
            )
            status(reason)
            return DownloadResult(success=False, error=reason)

        # ---------- Local exact trim (frame-accurate, QSV) ----------
        residual_start = start_sec - padded_start
        hw_encoder = _resolve_hw_encoder(tools["ffmpeg"], hardware_acceleration)
        status(f"Padded window downloaded ({padded_file}). Trimming locally to the exact "
               f"requested range (encoder={hw_encoder or 'libx264 software'})...")

        temp_out = str(Path(tmpdir) / f"exact.{ext}")
        ok2, log_tail2 = ffmpeg_manager.trim_local_file(
            tools["ffmpeg"], padded_file, residual_start, residual_start + duration, temp_out,
            on_line, frame_accurate=True, hw_encoder=hw_encoder,
        )
        if not ok2 or not Path(temp_out).exists():
            status(f"Local exact trim failed.\n{log_tail2}")
            _safe_delete(temp_out)
            return DownloadResult(success=False, error=f"FFmpeg trim failed:\n{log_tail2}")

        validation = validate_clip(tools["ffprobe"], temp_out, expected_duration)
        if not validation.ok:
            status(f"Trim produced a file but validation FAILED: {validation.reasons}")
            _safe_delete(temp_out)
            return DownloadResult(
                success=False,
                error=f"Validation failed after trim. Reasons: {validation.reasons}",
                validation=validation,
            )

        final_path = _finalize(temp_out, final_path, output_format, tools)
        status("Clip extracted and passed validation.")
        return DownloadResult(True, final_path, "Padded section download + local exact trim", validation)


def _resolve_hw_encoder(ffmpeg_path: str, preference: str) -> Optional[str]:
    """Pick a hardware encoder for the frame-accurate trim re-encode, per
    user preference (auto/none/qsv/nvenc/amf). Falls back to None
    (software libx264) if nothing suitable is detected - correctness and
    quality always win over using hardware, so software is a perfectly
    safe fallback, just slower."""
    if preference == "none":
        return None
    available = dependencies.detect_hardware_encoders(ffmpeg_path)
    order = {
        "qsv": ["h264_qsv"],
        "nvenc": ["h264_nvenc"],
        "amf": ["h264_amf"],
        "auto": ["h264_qsv", "h264_nvenc", "h264_amf"],
    }.get(preference, ["h264_qsv", "h264_nvenc", "h264_amf"])
    for candidate in order:
        if candidate in available:
            return candidate
    return None


def _find_produced_file(directory: str, stem: str) -> Optional[str]:
    d = Path(directory)
    if not d.exists():
        return None
    matches = sorted(d.glob(f"{stem}.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    matches = [m for m in matches if m.suffix.lower() not in (".part", ".ytdl", ".tmp")]
    return str(matches[0]) if matches else None


def _finalize(produced_path: str, final_path: str, output_format: str, tools: dict) -> str:
    """Rename/remux the produced file to match the requested container/name."""
    produced = Path(produced_path)
    target_ext = "mp4" if output_format.upper() == "MP4" else (
        "ts" if output_format.upper() == "TS" else "mkv"
    )
    target = Path(final_path).with_suffix(f".{target_ext}")

    if produced.suffix.lower().lstrip(".") == target_ext:
        if str(produced) != str(target):
            shutil.move(str(produced), str(target))
        return str(target)

    if target_ext == "mp4":
        vcodec, acodec = ffmpeg_manager.probe_codecs_for_container(tools["ffprobe"], str(produced))
        if ffmpeg_manager.is_mp4_compatible(vcodec, acodec):
            ok, _ = ffmpeg_manager.remux(tools["ffmpeg"], str(produced), str(target))
            if ok:
                _safe_delete(str(produced))
                return str(target)
        logger.warning("Codecs %s/%s not MP4-safe; keeping MKV container instead.", vcodec, acodec)
        target = target.with_suffix(".mkv")
        shutil.move(str(produced), str(target))
        return str(target)

    shutil.move(str(produced), str(target))
    return str(target)


def _safe_delete(path: Optional[str]):
    if not path:
        return
    try:
        p = Path(path)
        if p.exists():
            p.unlink()
    except Exception as e:
        logger.warning("Could not delete temp/invalid file %s: %s", path, e)
