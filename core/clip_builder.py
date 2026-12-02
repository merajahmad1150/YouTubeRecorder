"""
Builds the final clip from the two assembled original-stream files.

Sync strategy (this is the part that failed in every earlier tool):
  * video and audio are NEVER cut with independent guesses. Both are placed on
    the same media timeline (the player's own timeline, reported by the browser
    for every chunk and, when present, also stored inside the files);
  * the requested [start, end] is converted to each file's own time using that
    shared timeline, then both streams are trimmed with filters that use the
    SAME absolute start (exact mode) or from the SAME keyframe (copy mode);
  * the finished file is verified (see record_validator.py).
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Callable, Optional

from core.hw_encoder import AUDIO_AAC, AUDIO_OPUS, EncoderChoice
from core.mse_assembler import TrackPlan
from core.process_utils import run_capture, run_streamed
from core.record_models import Cancelled, RecordError, RecordJob
from utils.logging_setup import get_logger

logger = get_logger()


def probe(ffprobe: str, path: str) -> dict:
    r = run_capture([ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", path], timeout=120)
    if r.returncode != 0:
        raise RecordError(f"ffprobe failed on {path}: {(r.stderr or '').strip()[-400:]}", kind="probe")
    return json.loads(r.stdout or "{}")


def _fnum(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def video_stream(p: dict) -> dict:
    for s in p.get("streams", []):
        if s.get("codec_type") == "video":
            return s
    return {}


def audio_stream(p: dict) -> dict:
    for s in p.get("streams", []):
        if s.get("codec_type") == "audio":
            return s
    return {}


def fps_of(stream: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        v = stream.get(key) or "0/1"
        try:
            n, d = v.split("/")
            if float(d) > 0 and float(n) > 0:
                return float(n) / float(d)
        except Exception:
            pass
    return 30.0


def keyframes_raw(ffprobe: str, path: str) -> list[float]:
    r = run_capture([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                     "packet=pts_time,flags", "-of", "csv=p=0", path], timeout=300)
    out: list[float] = []
    for line in (r.stdout or "").splitlines():
        parts = line.strip().split(",")
        if len(parts) >= 2 and parts[1].startswith("K") and parts[0] not in ("", "N/A"):
            out.append(float(parts[0]))
    return sorted(out)


def track_origin(plan: TrackPlan, pinfo: dict) -> dict:
    """media-time that corresponds to time 0 of this file once ffmpeg has shifted it to start at 0."""
    fstart = _fnum((pinfo.get("format") or {}).get("start_time"))
    base = plan.base
    if abs(fstart - base) <= 0.2:
        mode, origin, note = "absolute", fstart, "file timestamps match the browser timeline"
    elif abs(fstart) <= 0.2:
        mode, origin, note = "relative", base, "file timestamps restart at 0; using the browser timeline"
    else:
        if abs(fstart - base) < abs(fstart):
            mode, origin = "absolute?", fstart
        else:
            mode, origin = "relative?", base
        note = f"UNEXPECTED: file starts at {fstart:.3f}s but browser reported {base:.3f}s"
    return {"fstart": fstart, "base": base, "mode": mode, "origin": origin, "note": note}


def _progress_parser(total_seconds: float, progress: Callable[[float, str], None], phase: str):
    def on_line(line: str):
        m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
        if m:
            sec = int(m.group(1)) / 1_000_000.0
            progress(max(0.0, min(1.0, sec / max(0.001, total_seconds))), phase)
    return on_line


def _nominal_fps(fps: float) -> str:
    """Snap a measured frame rate to the usual rational value (webm timestamps jitter at 1 ms)."""
    table = {23.976: "24000/1001", 24.0: "24/1", 25.0: "25/1", 29.97: "30000/1001", 30.0: "30/1",
             48.0: "48/1", 50.0: "50/1", 59.94: "60000/1001", 60.0: "60/1"}
    best = min(table, key=lambda k: abs(k - fps))
    return table[best] if abs(best - fps) / best < 0.02 else f"{fps:.3f}"


def build_clip(job: RecordJob, vplan: TrackPlan, aplan: TrackPlan, out_path: Path, encoder: Optional[EncoderChoice],
               status: Callable[[str], None], progress: Callable[[float, str], None],
               cancel: threading.Event, fallback: Optional[EncoderChoice] = None) -> dict:
    start, end = job.start_sec, job.end_sec
    dur = end - start
    pv = probe(job.ffprobe, vplan.path)
    pa = probe(job.ffprobe, aplan.path)
    ov = track_origin(vplan, pv)
    oa = track_origin(aplan, pa)
    for name, o in (("video", ov), ("audio", oa)):
        status(f"{name} file: start_time={o['fstart']:.3f}s stream_base={o['base']:.3f}s -> {o['mode']} ({o['note']})")
    mismatch = abs((ov["origin"]) - (oa["origin"]))
    info = {"video_origin": ov, "audio_origin": oa, "origin_gap_s": round(mismatch, 4)}
    if ov["mode"].endswith("?") or oa["mode"].endswith("?"):
        info["warning"] = "timestamp origin was ambiguous; verify sync in the result"

    vs, ve = start - ov["origin"], end - ov["origin"]
    as_, ae = start - oa["origin"], end - oa["origin"]
    ext = out_path.suffix.lower()
    tail = ["-movflags", "+faststart"] if ext == ".mp4" else []
    base_cmd = [job.ffmpeg, "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-nostats"]

    def run(cmd, total, phase):
        status("ffmpeg: " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
        return run_streamed(cmd, on_line=_progress_parser(total, progress, phase), stall_timeout=300,
                            cancel_event=cancel, log_prefix="ffmpeg-final")

    if job.cut_mode == "copy":
        raws = keyframes_raw(job.ffprobe, vplan.path)
        raw_start = vs + ov["fstart"]
        prior = [k for k in raws if k <= raw_start + 0.001]
        if not prior:
            raise RecordError("No keyframe at or before the start time in the captured video.", kind="coverage")
        k_raw = prior[-1]
        k_abs = (k_raw - ov["fstart"]) + ov["origin"]
        v_ss = k_raw - ov["fstart"]
        a_ss = k_abs - oa["origin"]
        out_dur = end - k_abs
        status(f"Lossless copy: starting at the keyframe {k_abs:.3f}s ({start - k_abs:.2f}s before your start) "
               f"so the picture is clean; clip length {out_dur:.2f}s")
        cmd = base_cmd + ["-ss", f"{v_ss:.6f}", "-i", vplan.path, "-ss", f"{a_ss:.6f}", "-i", aplan.path,
                          "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-t", f"{out_dur:.6f}"] + tail + [str(out_path)]
        info.update({"mode": "copy", "keyframe_abs": k_abs, "extra_lead_s": round(start - k_abs, 3), "expected_duration": out_dur})
        res = run(cmd, out_dur, "copying")
        if res.cancelled:
            raise Cancelled()
        if not res.ok:
            raise RecordError(f"ffmpeg failed (code {res.returncode}, stalled={res.stalled}):\n{res.tail_text(14)}", kind="ffmpeg")
        progress(1.0, "copying done")
    else:
        if encoder is None:
            raise RecordError("internal: encoder missing for exact mode", kind="internal")
        vfps = _nominal_fps(fps_of(video_stream(pv)))
        fc = (f"[0:v:0]trim=start={vs:.6f}:end={ve:.6f},setpts=PTS-STARTPTS[v];"
              f"[1:a:0]atrim=start={as_:.6f}:end={ae:.6f},asetpts=PTS-STARTPTS[a]")
        a_first = AUDIO_AAC if ext == ".mp4" else AUDIO_OPUS
        plan = [(encoder, a_first)]
        if fallback is not None:
            plan.append((fallback, a_first))
        plan.append((fallback or encoder, AUDIO_AAC if a_first is AUDIO_OPUS else AUDIO_OPUS))
        res = None
        for i, (enc, acodec) in enumerate(plan, 1):
            status(f"Exact cut try {i}/{len(plan)}: video {enc.label}; audio {acodec[1]}; {vfps} fps constant")
            for n in enc.notes:
                status("  note: " + n)
            cmd = (base_cmd + ["-i", vplan.path, "-i", aplan.path, "-filter_complex", fc, "-map", "[v]", "-map", "[a]"]
                   + enc.args + ["-r:v", vfps, "-fps_mode:v", "cfr"] + acodec + tail + [str(out_path)])
            res = run(cmd, dur, "encoding")
            if res.cancelled:
                raise Cancelled()
            if res.ok:
                info.update({"mode": "exact", "encoder": enc.label, "audio_codec": acodec[1], "expected_duration": dur,
                             "fps": vfps, "cut_tries": i})
                break
            status(f"  try {i} failed (code {res.returncode}): {res.tail_text(6)}")
        if not res or not res.ok:
            raise RecordError(f"ffmpeg failed on every encoder/audio combination (last code {res.returncode}):\n"
                              f"{res.tail_text(14)}", kind="ffmpeg")
        progress(1.0, "encoding done")
    info["video_probe_fps"] = fps_of(video_stream(pv))
    info["source_video"] = {"codec": video_stream(pv).get("codec_name"), "w": video_stream(pv).get("width"),
                            "h": video_stream(pv).get("height")}
    info["source_audio"] = {"codec": audio_stream(pa).get("codec_name")}
    return info
