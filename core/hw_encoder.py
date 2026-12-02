"""
Chooses the video encoder for the final clip.

`ffmpeg -encoders` lists h264_qsv on every build that was compiled with it,
even when the GPU/driver cannot actually encode (the old code only grepped
that list). Here every candidate is TEST-ENCODED for one second with the exact
options that will be used, and the verdict is cached per ffmpeg build. If QSV
does not truly work on this machine the app falls back to libx264 (CPU)
automatically and says so in the log - quality never silently suffers.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field

from core.process_utils import run_capture
from utils.config import CONFIG_DIR
from utils.logging_setup import get_logger

logger = get_logger()

CACHE_PATH = CONFIG_DIR / "hw_cache.json"


@dataclass
class EncoderChoice:
    name: str
    label: str
    args: list[str]
    hw: bool
    notes: list[str] = field(default_factory=list)


def _target_bitrate_mbps(height: int, fps: float) -> int:
    base = 8 if height <= 720 else 14 if height <= 1080 else 26 if height <= 1440 else 48
    if fps and fps > 40:
        base = int(base * 1.4)
    return base


AUDIO_OPUS = ["-c:a", "libopus", "-b:a", "192k", "-vbr", "on"]
AUDIO_AAC = ["-c:a", "aac", "-b:a", "256k"]
ARGS_VERSION = "v4"   # bump when option lists change so an old cached verdict is never trusted


def candidates(height: int, fps: float, x264_preset: str, preference: str) -> list[EncoderChoice]:
    """EVERY option here carries a ':v' stream scope. The first version used an unscoped
    '-global_quality', ffmpeg applied it to the AUDIO encoder too, and libopus refused to open
    ('Quality-based encoding not supported') - log 2026-10-13_22-54-16."""
    b = _target_bitrate_mbps(height, fps)
    qsv_icq = EncoderChoice("h264_qsv", "Intel Quick Sync (quality mode)", [
        "-c:v", "h264_qsv", "-preset:v", "veryslow", "-global_quality:v", "15", "-profile:v", "high", "-pix_fmt", "nv12"], True)
    qsv_vbr = EncoderChoice("h264_qsv", f"Intel Quick Sync (bitrate mode {b} Mbps)", [
        "-c:v", "h264_qsv", "-preset:v", "slow", "-b:v", f"{b}M", "-maxrate:v", f"{int(b * 1.5)}M",
        "-profile:v", "high", "-pix_fmt", "nv12"], True)
    nvenc = EncoderChoice("h264_nvenc", "NVIDIA NVENC", [
        "-c:v", "h264_nvenc", "-preset:v", "p7", "-rc:v", "vbr", "-cq:v", "17", "-b:v", "0", "-pix_fmt", "yuv420p"], True)
    amf = EncoderChoice("h264_amf", "AMD AMF", [
        "-c:v", "h264_amf", "-quality:v", "quality", "-rc:v", "cqp", "-qp_i:v", "16", "-qp_p:v", "18", "-pix_fmt", "yuv420p"], True)
    x264 = EncoderChoice("libx264", f"libx264 CPU (preset {x264_preset}, CRF 14)", [
        "-c:v", "libx264", "-preset:v", x264_preset, "-crf:v", "14", "-profile:v", "high", "-pix_fmt", "yuv420p"], False)
    if preference == "none":
        return [x264]
    if preference == "qsv":
        return [qsv_icq, qsv_vbr, x264]
    if preference == "nvenc":
        return [nvenc, x264]
    if preference == "amf":
        return [amf, x264]
    return [qsv_icq, qsv_vbr, nvenc, amf, x264]


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(c: dict) -> None:
    try:
        CACHE_PATH.write_text(json.dumps(c, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning("could not write hw cache: %s", e)


def _listed(ffmpeg: str, name: str) -> bool:
    try:
        r = run_capture([ffmpeg, "-hide_banner", "-encoders"], timeout=30)
        return name in (r.stdout or "")
    except Exception:
        return False


def test_encode(ffmpeg: str, choice: EncoderChoice, timeout: float = 60) -> tuple[bool, str]:
    # same shape as the real job: video + audio through a filter graph, VIDEO options scoped, audio encoder present
    fc = ("[0:v]trim=start=0:end=1,setpts=PTS-STARTPTS[v];[1:a]atrim=start=0:end=1,asetpts=PTS-STARTPTS[a]")
    args = [ffmpeg, "-hide_banner", "-y", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "1.2", "-filter_complex", fc,
            "-map", "[v]", "-map", "[a]", *choice.args, "-r:v", "30", "-fps_mode:v", "cfr", *AUDIO_OPUS, "-f", "null", "-"]
    try:
        r = run_capture(args, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"test encode timed out after {timeout}s"
    except Exception as e:
        return False, str(e)
    if r.returncode == 0:
        return True, "ok"
    tail = "\n".join((r.stderr or "").strip().splitlines()[-4:])
    return False, tail or f"exit code {r.returncode}"


def choose_video_encoder(ffmpeg: str, preference: str = "auto", height: int = 1080, fps: float = 30.0,
                         x264_preset: str = "medium", force_retest: bool = False, quiet: bool = False) -> EncoderChoice:
    """quiet=True is used for the software FALLBACK lookup, so the log only names the encoder that is really used first
    (the 11-02 log said 'libx264' while Quick Sync was cutting the clip)."""
    cache = _load_cache()
    try:
        stamp = f"{ffmpeg}|{os.path.getmtime(ffmpeg):.0f}"
    except OSError:
        stamp = ffmpeg
    entry = cache.get(stamp, {})
    notes: list[str] = []
    for cand in candidates(height, fps, x264_preset, preference):
        key = f"{cand.name}|{hashlib.md5(' '.join(cand.args).encode()).hexdigest()[:8]}|{ARGS_VERSION}" if cand.hw else "libx264"
        if not cand.hw:
            cand.notes = notes
            (logger.debug if quiet else logger.info)("Video encoder%s: %s", " (fallback, not used unless needed)" if quiet else "", cand.label)
            return cand
        if not _listed(ffmpeg, cand.name):
            notes.append(f"{cand.name} not compiled into this ffmpeg")
            continue
        verdict = entry.get(key)
        if verdict is None or force_retest:
            ok, why = test_encode(ffmpeg, cand)
            entry[key] = {"ok": ok, "why": why}
            cache[stamp] = entry
            _save_cache(cache)
            logger.info("Encoder self-test %s: %s (%s)", cand.label, "PASS" if ok else "FAIL", why)
        else:
            ok, why = verdict["ok"], verdict["why"]
            logger.info("Encoder self-test (cached) %s: %s", cand.label, "PASS" if ok else "FAIL")
        if ok:
            cand.notes = notes
            if not quiet:
                logger.info("Video encoder: %s", cand.label)
            return cand
        notes.append(f"{cand.label}: {why.splitlines()[-1] if why else 'failed'}")
    raise RuntimeError("no usable video encoder (not even libx264)")
