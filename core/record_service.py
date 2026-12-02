"""
High level "record this part of the video" job: preflight -> capture (with
engine fallback and automatic retry) -> assemble -> cut -> verify -> report.
Everything is logged with timestamps; nothing is hidden.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from core import clip_builder, compat_builder, direct_engine, mse_assembler, record_engine, record_validator
from core.capture_store import CaptureStore
from core.hw_encoder import choose_video_encoder
from core.record_models import Cancelled, RecordError, RecordJob, RecordResult, extract_video_id
from utils.filenames import build_output_filename, unique_path
from utils.logging_setup import get_logger
from utils.timestamps import format_timestamp

logger = get_logger()

JOB_LOCK = threading.Lock()   # one recording at a time (the recorder browser profile cannot be shared)

HARD_STOP_KINDS = {"input", "disk"}   # nothing else can fix these - stop at once


def _free_space_ok(path: Path, need_bytes: int) -> tuple[bool, int]:
    free = shutil.disk_usage(path).free
    return free >= need_bytes, free


def _bytes_per_second_guess(height: int) -> int:
    mbps = 4 if height <= 720 else 8 if height <= 1080 else 16 if height <= 1440 else 40
    return int(mbps * 1_000_000 / 8)


def record_clip(job: RecordJob, on_status: Callable[[str], None], on_progress: Callable[[float, str], None],
                cancel: Optional[threading.Event] = None) -> RecordResult:
    if not JOB_LOCK.acquire(blocking=False):
        on_status("Another recording is already running - wait for it to finish.")
        return RecordResult(False, error="Another recording is already running.")
    try:
        return _record_clip_locked(job, on_status, on_progress, cancel)
    finally:
        JOB_LOCK.release()


def _simulate(job: RecordJob, out_path: Path, status, cancel, t_all: float) -> RecordResult:
    """SIMULATE button: everything up to the download is real (stream choice, indexes, byte ranges, disk, file name);
    nothing is downloaded or encoded. Shows what a real run would do and roughly how long it takes."""
    status("=== SIMULATION (nothing is downloaded or encoded) ===")
    plan = direct_engine.build_plan(job, status, cancel, need_audio=True)
    mb = plan["total_bytes"] / 1048576
    hdr_speed = None
    # speed guess: the real header read (1 MB) timing is the only measurement we have without downloading
    if plan.get("header_seconds"):
        hdr_speed = max(0.05, 2.0 / max(0.2, plan["header_seconds"]))
    dl_s = mb / hdr_speed if hdr_speed else None
    enc_s = job.duration * (1.3 if job.hw_preference != "none" else 2.5)       # measured on this laptop: QSV ~1.2x real time
    ver_s = job.duration * 0.25 if job.verify_decode else 0
    lines = [f"Streams: video {plan['vfmt'].get('width')}x{plan['vfmt'].get('height')} {plan['vfmt'].get('vcodec')} | "
             f"audio {plan['afmt'].get('acodec')} ({plan['afmt'].get('format_id')})",
             f"Clip: {format_timestamp(int(job.start_sec))} -> {format_timestamp(int(job.end_sec))} ({job.duration:.1f}s)",
             f"Download: {mb:.1f} MB" + (f" (about {dl_s / 60:.1f} min at the speed measured while reading the headers - rough)" if dl_s else ""),
             f"Encode: about {enc_s / 60:.1f} min, verification about {ver_s / 60:.1f} min",
             f"File: {out_path}"]
    for ln in lines:
        status("SIMULATION: " + ln)
    report = {"simulation": True, "lines": lines, "total_mb": round(mb, 1), "notes": plan["notes"]}
    status(f"SIMULATION finished in {time.monotonic() - t_all:.0f}s - nothing was downloaded.")
    return RecordResult(True, None, None, "simulation", None, report)


def _record_clip_locked(job: RecordJob, on_status: Callable[[str], None], on_progress: Callable[[float, str], None],
                        cancel: Optional[threading.Event] = None) -> RecordResult:
    cancel = cancel or threading.Event()
    t_all = time.monotonic()

    def status(msg: str):
        logger.info(msg)
        on_status(msg)

    report: dict = {"started": datetime.now().isoformat(timespec="seconds"), "job": {
        k: v for k, v in job.__dict__.items() if k not in ("browser_extra_args",)}}
    work: Optional[Path] = None
    try:
        # ------------------------------------------------------------ preflight
        if job.end_sec - job.start_sec < 1:
            raise RecordError("End time must be at least 1 second after the start time.", kind="input")
        out_dir = Path(job.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        probe_file = out_dir / ".write_test"
        try:
            probe_file.write_text("ok")
            probe_file.unlink()
        except Exception as e:
            raise RecordError(f"Output folder is not writable: {out_dir} ({e})", kind="input")
        height_guess = job.quality_height or 1080
        need = int(_bytes_per_second_guess(height_guess) * (job.duration + job.pad_before + job.pad_after) * 3.5)
        ok, free = _free_space_ok(out_dir, need)
        status(f"Disk check: need about {need / 1e9:.2f} GB (capture + assembled + clip), free {free / 1e9:.1f} GB -> "
               f"{'OK' if ok else 'NOT ENOUGH'}")
        if not ok:
            raise RecordError("Not enough free disk space in the output drive.", kind="disk")

        try:
            vid = extract_video_id(job.url) if not (job.page_url_override or job.direct_override) else "selftest"
        except ValueError as e:
            raise RecordError(str(e), kind="input")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        work = out_dir / "_work" / f"{stamp}_{vid}"
        work.mkdir(parents=True, exist_ok=True)
        status(f"Working folder: {work}")
        ext = ".mp4" if job.output_format.upper() == "MP4" else ".mkv"
        name = build_output_filename(job.title, format_timestamp(int(job.start_sec)), format_timestamp(int(job.end_sec)),
                                     ext.lstrip("."), job.filename_prefix or None, job.custom_name or None)
        out_path = unique_path(out_dir / name)
        if job.custom_name and out_path.stem != Path(name).stem:
            status(f"A file with that name already exists - saving as '{out_path.name}' (nothing is overwritten)")
        status(f"Output file: {out_path}")

        if job.dry_run:
            return _simulate(job, out_path, status, cancel, t_all)

        # ------------------------------------------------------------ capture
        engines = {"auto": ["direct", "tap", "capture"], "direct": ["direct"], "tap": ["tap"],
                   "capture": ["capture"]}[job.engine]
        windows = {"hidden": ["hidden", "offscreen"], "offscreen": ["offscreen"], "visible": ["visible"]}.get(
            job.window_mode, ["hidden", "offscreen"])
        queue_: list[tuple[str, Optional[str]]] = []
        for eng in engines:
            if eng == "direct":
                queue_.append(("direct", None))
            elif eng == "tap":
                queue_ += [("tap", w) for w in windows] + [("tap", windows[-1])]   # last one = one more retry
            else:
                queue_.append(("capture", windows[-1]))
        outcome: Optional[dict] = None
        store: Optional[CaptureStore] = None
        vplan = aplan = None
        clip_info: dict = {}
        used = None
        attempts_log: list[dict] = []
        encoder = None
        for n_try, (engine, wmode) in enumerate(queue_, 1):
            if cancel.is_set():
                raise Cancelled()
            cap_dir = work / f"capture_{n_try}_{engine}"
            store = CaptureStore(cap_dir)
            label = engine + (f"/{wmode}" if wmode else "")
            status(f"=== Attempt {n_try}/{len(queue_)}: engine={label} ===")
            try:
                if wmode:
                    job.window_mode = wmode
                if engine == "direct":
                    outcome, vplan, aplan = direct_engine.run_direct_capture(job, cap_dir, status, on_progress, cancel)
                elif engine == "tap":
                    outcome = record_engine.run_tap_capture(job, store, status, on_progress, cancel)
                else:
                    outcome = record_engine.run_compat_capture(job, store, status, on_progress, cancel)
                store.close()
                # ---------------- assemble + cut for this capture
                wanted_h = outcome.get("height") or record_engine.HEIGHT_OF.get(outcome.get("level") or "", job.quality_height)
                if engine in ("tap", "direct"):
                    if engine == "tap":
                        status("Assembling the original video/audio streams from the captured segments...")
                        groups = mse_assembler.build_groups(cap_dir)
                        for line in mse_assembler.describe(groups, job.start_sec, job.end_sec):
                            status("  " + line)
                        gv = mse_assembler.select_group(groups, "video", job.start_sec, job.end_sec, wanted_h)
                        ga = mse_assembler.select_group(groups, "audio", job.start_sec, job.end_sec)
                        if gv is None or ga is None:
                            raise RecordError("The capture has no usable video or audio group.", kind="coverage")
                        vplan = mse_assembler.build_track(gv, cap_dir, work / "video_track.bin", job.start_sec, job.end_sec)
                        aplan = mse_assembler.build_track(ga, cap_dir, work / "audio_track.bin", job.start_sec, job.end_sec)
                    from core.container_probe import size_ok
                    if wanted_h and not size_ok(vplan.width, vplan.height, wanted_h):
                        raise RecordError(
                            f"Captured picture is {vplan.width}x{vplan.height} but {wanted_h}p was requested "
                            f"(the stream did not stay at the chosen quality).", kind="coverage")
                    vp = clip_builder.probe(job.ffprobe, vplan.path)
                    vs = clip_builder.video_stream(vp)
                    fps = clip_builder.fps_of(vs)
                    encoder = fallback_enc = None
                    if job.cut_mode != "copy":
                        h_enc = int(vs.get("height") or wanted_h or 1080)
                        encoder = choose_video_encoder(job.ffmpeg, job.hw_preference, h_enc, fps, job.x264_preset)
                        fallback_enc = choose_video_encoder(job.ffmpeg, "none", h_enc, fps, job.x264_preset, quiet=True) if encoder.hw else None
                    status("Cutting the exact range (shared timeline for picture and sound)...")
                    clip_info = clip_builder.build_clip(job, vplan, aplan, out_path, encoder, status, on_progress, cancel,
                                                        fallback=fallback_enc)
                    report["tracks"] = {"video": vplan.__dict__, "audio": aplan.__dict__}
                else:
                    encoder = choose_video_encoder(job.ffmpeg, job.hw_preference, wanted_h or 1080, 30.0, job.x264_preset)
                    clip_info = compat_builder.build_clip_from_recording(job, store, out_path, encoder, status, on_progress, cancel)
                used = engine
                break
            except RecordError as e:
                store.close()
                attempts_log.append({"engine": label, "try": n_try, "kind": e.kind, "error": str(e)})
                status(f"Attempt {n_try} ({label}) failed [{e.kind}]: {e}")
                if e.kind == "cancelled":
                    raise
                if e.kind in HARD_STOP_KINDS:
                    raise
                if e.kind in ("no_browser", "browser") and engine != "direct":
                    # no browser at all: skip the remaining browser attempts
                    queue_ = [q for i, q in enumerate(queue_) if i < n_try or q[0] == "direct"]
                if n_try < len(queue_):
                    status(f"Trying the next method: {queue_[n_try][0]}" + (f" ({queue_[n_try][1]} window)" if queue_[n_try][1] else ""))
        if not used:
            last = attempts_log[-1] if attempts_log else {"error": "unknown"}
            raise RecordError("Recording failed with every method. Last error: " + last.get("error", ""), kind="all_failed")

        # ------------------------------------------------------------ verify
        status("Verifying the finished clip (probe + full decode)...")
        wanted = outcome.get("height") or record_engine.HEIGHT_OF.get(outcome.get("level") or "", job.quality_height)
        val = record_validator.validate_recording(
            job.ffmpeg, job.ffprobe, str(out_path), clip_info.get("expected_duration", job.duration), wanted,
            min_duration=clip_info.get("expected_duration") if clip_info.get("mode") == "copy" else None,
            verify_decode=job.verify_decode, progress=on_progress, cancel=cancel)
        report.update({"engine_used": used, "capture": {k: v for k, v in outcome.items() if k != "final_info"},
                       "capture_final_player_state": outcome.get("final_info"), "clip": clip_info,
                       "validation": val, "attempts": attempts_log, "output": str(out_path),
                       "elapsed_s": round(time.monotonic() - t_all, 1)})
        report_path = out_path.with_suffix(out_path.suffix + ".report.json")
        report_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        if not val["ok"]:
            raise RecordError("The clip was written but FAILED verification: " + "; ".join(
                f"{c['check']}: {c['detail']}" for c in val["checks"] if not c["ok"] and c["severe"]), kind="validation")
        status(f"DONE in {time.monotonic() - t_all:.0f}s -> {out_path}")
        on_progress(1.0, "done")
        return RecordResult(True, str(out_path), str(report_path), used, None, report)
    except Cancelled:
        status("Cancelled.")
        return RecordResult(False, error="Cancelled by user", report=report)
    except RecordError as e:
        status(f"FAILED ({e.kind}): {e}")
        report.update({"error": str(e), "error_kind": e.kind})
        try:
            if work:
                (work / "failure_report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        except Exception:
            pass
        return RecordResult(False, error=str(e), report=report)
    except Exception as e:
        logger.exception("Unexpected error in record_clip")
        status(f"CRASH: {type(e).__name__}: {e}")
        return RecordResult(False, error=f"{type(e).__name__}: {e}", report=report)
    finally:
        if work and work.exists():
            if job.keep_temp or (report.get("error") and not report.get("output")):
                logger.info("Keeping working folder for inspection: %s", work)
            else:
                shutil.rmtree(work, ignore_errors=True)
                try:
                    (work.parent).rmdir()
                except OSError:
                    pass
