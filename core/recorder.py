"""
Orchestrates the LIVE STREAM workflow end-to-end.

YouTube Live -> Streamlink -> (piped) -> FFmpeg (-c copy) -> local file,
writing only the requested [start,end] interval.

Because a live stream cannot be seeked backward, "Stream Start"/"Stream End"
are treated as elapsed time since this tool began monitoring the stream
(i.e. t=0 is the moment Streamlink successfully connects). If the user
connects late - past the requested start - recording begins immediately
and simply runs until the requested end time. This behavior is shown
clearly in the GUI status log at every step.

Reliability features implemented here:
- Wait-for-live polling (Option B) or immediate connect (Option A)
- Configurable retry attempts / retry delay on disconnect
- Segment-per-reconnect (never destroys a recording on a dropped connection;
  segments are kept individually and, when compatible, concatenated)
- FFprobe validation of the final output
- Every step logged with a timestamp; nothing hidden
"""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core import streamlink_manager
from core.validator import validate_clip
from utils.disk import check_disk_space, check_output_writable
from utils.filenames import build_output_filename
from utils.logging_setup import get_logger
from utils.timestamps import format_timestamp

logger = get_logger()
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

StatusCallback = Callable[[str], None]


@dataclass
class RecorderConfig:
    streamlink_path: str
    ffmpeg_path: str
    ffprobe_path: str
    url: str
    start_sec: int
    end_sec: int
    quality_label: str
    output_format: str
    output_dir: str
    filename_prefix: str
    wait_for_live: bool
    retry_attempts: int = 5
    retry_delay_seconds: int = 10
    auto_reconnect: bool = True
    poll_interval_seconds: int = 10


@dataclass
class RecorderResult:
    success: bool
    output_path: Optional[str] = None
    segments: list = field(default_factory=list)
    error: Optional[str] = None


class LiveRecorder:
    """Runs in a background thread. `on_status` / `on_line` callbacks are
    used to stream progress into the GUI without blocking it."""

    def __init__(self, cfg: RecorderConfig, on_status: StatusCallback,
                 on_line: Optional[StatusCallback] = None):
        self.cfg = cfg
        self.on_status = on_status
        self.on_line = on_line or (lambda _l: None)
        self._stop_requested = threading.Event()
        self._current_proc: Optional[subprocess.Popen] = None
        self._current_streamlink_proc: Optional[subprocess.Popen] = None

    def request_stop(self):
        logger.info("User requested STOP RECORDING.")
        self._stop_requested.set()
        self._terminate_current()

    def _terminate_current(self):
        for proc in (self._current_proc, self._current_streamlink_proc):
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass

    def _status(self, msg: str):
        logger.info(msg)
        self.on_status(msg)

    # ------------------------------------------------------------------
    def run(self) -> RecorderResult:
        cfg = self.cfg

        writable, msg = check_output_writable(cfg.output_dir)
        if not writable:
            return RecorderResult(False, error=msg)

        est_duration = cfg.end_sec - cfg.start_sec
        disk = check_disk_space(cfg.output_dir, cfg.quality_label, est_duration)
        self._status(disk.message)
        if not disk.ok:
            return RecorderResult(False, error=disk.message)

        # -------- Stage 1: connect / wait for live --------
        info = None
        attempt = 0
        while not self._stop_requested.is_set():
            self._status(f"Checking stream status for {cfg.url} ...")
            info = streamlink_manager.check_live_status(cfg.streamlink_path, cfg.url)
            if info.is_live:
                self._status(f"Stream detected! Available qualities: {info.available_qualities}")
                break
            if not cfg.wait_for_live:
                return RecorderResult(False, error=f"Stream is not live: {info.error or 'unknown reason'}")
            attempt += 1
            self._status(
                f"Stream not live yet. Waiting... (check #{attempt}, "
                f"next check in {cfg.poll_interval_seconds}s)"
            )
            if self._stop_requested.wait(cfg.poll_interval_seconds):
                return RecorderResult(False, error="Stopped by user while waiting for stream to go live.")

        if self._stop_requested.is_set() or info is None:
            return RecorderResult(False, error="Stopped by user.")

        quality_selector = streamlink_manager.resolve_quality_selector(
            cfg.quality_label, info.available_qualities
        )

        # -------- Stage 2: figure out timing relative to connect time --------
        connect_time = time.monotonic()
        title = info.title or "livestream"
        ext = "mkv" if cfg.output_format.upper() != "TS" else "ts"
        base_name = build_output_filename(
            title, format_timestamp(cfg.start_sec), format_timestamp(cfg.end_sec), ext, cfg.filename_prefix,
        )
        final_path = str(Path(cfg.output_dir) / base_name)

        wait_before_recording = max(0, cfg.start_sec)  # t=0 == connect time, see module docstring
        self._status(
            f"Connected. Treating this moment as the stream's elapsed t=0 "
            f"(live streams cannot be rewound). Will begin writing at "
            f"+{format_timestamp(wait_before_recording)} and stop at "
            f"+{format_timestamp(cfg.end_sec)}."
        )

        # -------- Stage 3: record with reconnect/retry --------
        segments: list[str] = []
        remaining_wait = wait_before_recording
        remaining_record = cfg.end_sec - cfg.start_sec
        attempt_no = 0

        while remaining_record > 0 and not self._stop_requested.is_set():
            attempt_no += 1
            if attempt_no > 1:
                self._status(f"Reconnect attempt {attempt_no}/{cfg.retry_attempts + 1} ...")

            if remaining_wait > 0:
                self._status(f"Buffering/discarding pre-roll: waiting {remaining_wait}s before writing to disk...")
                if self._stop_requested.wait(remaining_wait):
                    return RecorderResult(False, segments=segments, error="Stopped by user during pre-roll wait.")
                remaining_wait = 0

            seg_path = final_path if attempt_no == 1 else final_path.replace(
                f".{ext}", f"_part{attempt_no}.{ext}"
            )
            self._status(f"Recording segment -> {seg_path} (target {remaining_record}s)")

            ok, actual_recorded, reason = self._record_segment(
                quality_selector, seg_path, remaining_record
            )

            if Path(seg_path).exists() and Path(seg_path).stat().st_size > 0:
                segments.append(seg_path)

            if self._stop_requested.is_set():
                break

            if ok:
                remaining_record = 0
                break

            remaining_record = max(0, remaining_record - actual_recorded)
            self._status(f"Segment ended early ({reason}). Recorded ~{actual_recorded}s, {remaining_record}s remaining.")

            if remaining_record <= 0:
                break

            if not cfg.auto_reconnect or attempt_no > cfg.retry_attempts:
                self._status("Not reconnecting (auto-reconnect disabled or retry attempts exhausted).")
                break

            self._status(f"Connection lost. Retrying in {cfg.retry_delay_seconds} seconds... "
                         f"(attempt {attempt_no}/{cfg.retry_attempts})")
            if self._stop_requested.wait(cfg.retry_delay_seconds):
                break
            # re-check liveness before reconnecting
            recheck = streamlink_manager.check_live_status(cfg.streamlink_path, cfg.url)
            if not recheck.is_live:
                self._status("Livestream ended. Recording finalized with what was captured.")
                break

        if not segments:
            return RecorderResult(False, error="No data was recorded (connection failed immediately).")

        # -------- Stage 4: merge segments if more than one --------
        output_path = segments[0]
        if len(segments) > 1:
            self._status(f"Multiple segments captured ({len(segments)}); attempting to merge...")
            merged = self._merge_segments(segments, final_path)
            output_path = merged or segments[-1]

        # -------- Stage 5: validate --------
        expected = cfg.end_sec - cfg.start_sec
        validation = validate_clip(cfg.ffprobe_path, output_path, expected_duration_seconds=None)
        self._status(
            f"Recording finished: {output_path} | duration={validation.duration_seconds:.1f}s "
            f"size={validation.file_size_bytes/1_048_576:.2f}MB res={validation.width}x{validation.height} "
            f"vcodec={validation.video_codec} acodec={validation.audio_codec}"
        )
        if not validation.ok:
            self._status(f"Validation reported issues: {validation.reasons}")

        return RecorderResult(True, output_path=output_path, segments=segments)

    # ------------------------------------------------------------------
    def _record_segment(self, quality_selector: str, out_path: str, duration_sec: int) -> tuple[bool, int, str]:
        """Pipe Streamlink stdout into FFmpeg stdin, stream-copy to out_path,
        for up to duration_sec seconds. Returns (completed_fully, seconds_recorded, reason)."""
        cfg = self.cfg
        sl_args = streamlink_manager.build_streamlink_stdout_command(
            cfg.streamlink_path, cfg.url, quality_selector,
            retry_streams=cfg.retry_attempts, retry_delay=cfg.retry_delay_seconds,
        )
        ff_args = [
            cfg.ffmpeg_path, "-y", "-hide_banner",
            "-i", "pipe:0",
            "-c", "copy",
            "-t", str(duration_sec),
            "-avoid_negative_ts", "make_zero",
            out_path,
        ]

        logger.info("Streamlink: %s", " ".join(sl_args))
        logger.info("FFmpeg: %s", " ".join(ff_args))

        start = time.monotonic()
        try:
            self._current_streamlink_proc = subprocess.Popen(
                sl_args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=CREATE_NO_WINDOW,
            )
            self._current_proc = subprocess.Popen(
                ff_args, stdin=self._current_streamlink_proc.stdout,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW, bufsize=1,
            )
            if self._current_streamlink_proc.stdout:
                self._current_streamlink_proc.stdout.close()

            for line in self._current_proc.stdout:  # type: ignore
                line = line.rstrip()
                if line:
                    logger.debug("[ffmpeg-live] %s", line)
                    self.on_line(line)
                if self._stop_requested.is_set():
                    break

            self._current_proc.wait(timeout=30)
            ff_rc = self._current_proc.returncode
        except Exception as e:
            logger.exception("Live recording pipeline crashed")
            self._terminate_current()
            elapsed = int(time.monotonic() - start)
            return False, elapsed, f"pipeline exception: {e}"
        finally:
            sl_stderr = b""
            try:
                if self._current_streamlink_proc and self._current_streamlink_proc.stderr:
                    sl_stderr = self._current_streamlink_proc.stderr.read() or b""
            except Exception:
                pass
            if sl_stderr:
                logger.debug("[streamlink-live stderr] %s", sl_stderr.decode("utf-8", "replace")[-2000:])
            self._terminate_current()

        elapsed = int(time.monotonic() - start)
        if self._stop_requested.is_set():
            return True, elapsed, "stopped by user"
        if ff_rc == 0 and elapsed >= duration_sec - 2:
            return True, elapsed, "completed"
        return False, elapsed, f"ffmpeg exit code {ff_rc}"

    def _merge_segments(self, segments: list[str], final_path: str) -> Optional[str]:
        cfg = self.cfg
        list_file = Path(cfg.output_dir) / "temp" / "concat_list.txt"
        list_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(list_file, "w", encoding="utf-8") as f:
                for seg in segments:
                    f.write(f"file '{Path(seg).resolve()}'\n")
            args = [
                cfg.ffmpeg_path, "-y", "-f", "concat", "-safe", "0",
                "-i", str(list_file), "-c", "copy", final_path,
            ]
            logger.info("Merging segments: %s", " ".join(args))
            result = subprocess.run(args, capture_output=True, text=True, timeout=600,
                                     creationflags=CREATE_NO_WINDOW)
            if result.returncode == 0 and Path(final_path).exists():
                return final_path
            logger.warning("Segment merge failed, keeping individual segments: %s", result.stderr[-1000:])
            return None
        except Exception as e:
            logger.warning("Segment merge exception, keeping individual segments: %s", e)
            return None
        finally:
            try:
                list_file.unlink(missing_ok=True)
            except Exception:
                pass
