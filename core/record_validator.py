"""
Proof that a recording is good. Every check is logged and written into the
JSON report next to the clip, so "it worked" is verifiable, not a feeling.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional

from core.clip_builder import _fnum, audio_stream, fps_of, probe, video_stream
from core.container_probe import size_ok
from core.process_utils import run_streamed
from utils.logging_setup import get_logger

logger = get_logger()


def _check(checks: list[dict], name: str, ok: bool, detail: str, severe: bool = True):
    checks.append({"check": name, "ok": bool(ok), "detail": detail, "severe": severe})
    logger.info("VALIDATION %-22s %s  %s", name, "PASS" if ok else "FAIL", detail)


def decode_all(ffmpeg: str, path: str, expected_seconds: float, progress: Optional[Callable[[float, str], None]] = None,
               cancel=None) -> dict:
    """Decode every frame and sample; collect decoder errors and the real frame count."""
    frames = 0
    errors: list[str] = []

    def on_line(line: str):
        nonlocal frames
        m = re.match(r"frame=(\d+)", line)
        if m:
            frames = int(m.group(1))
            return
        m2 = re.match(r"out_time_(?:us|ms)=(\d+)", line)
        if m2 and progress:
            progress(min(1.0, int(m2.group(1)) / 1e6 / max(0.001, expected_seconds)), "verifying")
            return
        low = line.lower()
        if any(w in low for w in ("error", "invalid", "corrupt", "missing", "non monoton", "failed")) and "=" not in line[:12]:
            errors.append(line.strip())

    res = run_streamed([ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-progress", "pipe:1", "-nostats",
                        "-i", path, "-map", "0", "-f", "null", "-"], on_line=on_line, stall_timeout=300,
                       cancel_event=cancel, log_prefix="ffmpeg-verify")
    return {"ok": res.ok, "frames": frames, "errors": errors[:20], "rc": res.returncode}


def validate_recording(ffmpeg: str, ffprobe: str, path: str, expected_duration: float, wanted_height: int,
                       min_duration: Optional[float] = None, verify_decode: bool = True,
                       progress: Optional[Callable[[float, str], None]] = None, cancel=None) -> dict:
    checks: list[dict] = []
    details: dict = {}
    p = Path(path)
    _check(checks, "file exists", p.exists() and p.stat().st_size > 0, f"{p.stat().st_size / 1048576:.1f} MB" if p.exists() else "missing")
    if not p.exists():
        return {"ok": False, "checks": checks}
    info = probe(ffprobe, path)
    v, a = video_stream(info), audio_stream(info)
    _check(checks, "has video+audio", bool(v) and bool(a), f"video={v.get('codec_name')} audio={a.get('codec_name')}")
    if not v or not a:
        return {"ok": False, "checks": checks}
    fdur = _fnum((info.get("format") or {}).get("duration"))
    lo = (min_duration if min_duration is not None else expected_duration) - 0.25
    hi = expected_duration + 0.25
    _check(checks, "duration", lo <= fdur <= hi if min_duration is None else fdur >= lo,
           f"{fdur:.3f}s (expected {expected_duration:.3f}s)")
    vd, ad = _fnum(v.get("duration"), fdur), _fnum(a.get("duration"), fdur)
    _check(checks, "A/V length match", abs(vd - ad) <= 0.25, f"video {vd:.3f}s audio {ad:.3f}s")
    vs, as_ = _fnum(v.get("start_time")), _fnum(a.get("start_time"))
    _check(checks, "A/V start offset", abs(vs - as_) <= 0.08,
           f"video starts {vs:.3f}s audio starts {as_:.3f}s (diff {abs(vs - as_) * 1000:.0f} ms)")
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    _check(checks, "picture size", size_ok(w, h, wanted_height) if wanted_height else True,
           f"{w}x{h} (wanted {wanted_height or 'best'}p)")
    fps = fps_of(v)
    details.update({"width": w, "height": h, "fps": round(fps, 3), "duration": fdur,
                    "video_codec": v.get("codec_name"), "audio_codec": a.get("codec_name"),
                    "audio_rate": a.get("sample_rate"), "size_mb": round(p.stat().st_size / 1048576, 1)})
    if verify_decode:
        dec = decode_all(ffmpeg, path, fdur, progress, cancel)
        details["decode"] = dec
        _check(checks, "full decode", dec["ok"] and not dec["errors"],
               f"frames={dec['frames']} errors={len(dec['errors'])} {dec['errors'][:2]}")
        expected_frames = fdur * fps
        if expected_frames > 10 and dec["frames"]:
            ratio = dec["frames"] / expected_frames
            _check(checks, "frame count", 0.97 <= ratio <= 1.03,
                   f"{dec['frames']} frames vs ~{expected_frames:.0f} expected ({ratio * 100:.1f}%)", severe=False)
    ok = all(c["ok"] for c in checks if c["severe"])
    return {"ok": ok, "checks": checks, "details": details}
