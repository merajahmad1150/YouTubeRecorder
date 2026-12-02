"""
Process helpers shared by every module that launches external programs.

WHY THIS FILE EXISTS (found in logs/2026-08-29_19-12-40_gui.log and
logs/2026-08-29_19-33-35_gui.log): the old stall watchdog printed
"Stall watchdog: no output for 100s, killing process" and then NOTHING more
was ever logged - the worker thread hung forever. Cause: yt-dlp starts its
own ffmpeg child process; killing only the yt-dlp.exe parent leaves ffmpeg
alive, ffmpeg still holds the inherited stdout pipe open, so the reader loop
(`for line in proc.stdout`) never reaches end-of-file and blocks forever.

Fix, used everywhere now:
  1. kill the WHOLE process tree (taskkill /T on Windows, process group on
     POSIX), never just the parent;
  2. read output on a helper thread and poll a queue with a timeout, so the
     main flow can never be blocked by a pipe that is still held open.
"""

from __future__ import annotations

import os
import queue
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

from utils.logging_setup import get_logger

logger = get_logger()

# ffmpeg "-progress pipe:1" lines. They must not push the real error text out of the tail
# (that is exactly what hid the libopus error in the 2026-10-13 22:54 log) nor flood the log.
PROGRESS_LINE = re.compile(r"^(frame|fps|stream_\d+_\d+_q|bitrate|total_size|out_time_us|out_time_ms|out_time|"
                           r"dup_frames|drop_frames|speed|progress)=")

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def popen_flags() -> dict:
    """Keyword arguments that make a child killable as a whole tree."""
    if IS_WINDOWS:
        return {"creationflags": CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def kill_process_tree(proc: subprocess.Popen | None, grace_seconds: float = 2.0) -> None:
    """Terminate `proc` and every descendant. Safe to call repeatedly."""
    if proc is None:
        return
    pid = proc.pid
    if proc.poll() is not None and not IS_WINDOWS:
        # parent already gone; children may still linger in its group
        try:
            os.killpg(pid, signal.SIGKILL)
        except Exception:
            pass
        return
    logger.warning("Killing process tree (pid=%s)", pid)
    try:
        if IS_WINDOWS:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW,
            )
        else:
            try:
                os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + grace_seconds
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.05)
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    except Exception as e:  # never let cleanup crash the caller
        logger.error("kill_process_tree failed for pid=%s: %s", pid, e)
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


@dataclass
class RunResult:
    returncode: Optional[int] = None
    tail: list[str] = field(default_factory=list)
    stalled: bool = False
    timed_out: bool = False
    cancelled: bool = False
    start_error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return (self.returncode == 0 and not self.stalled and not self.timed_out
                and not self.cancelled and self.start_error is None)

    def tail_text(self, n: int = 12) -> str:
        return "\n".join(self.tail[-n:])


def run_streamed(
    args: Sequence[str],
    on_line: Optional[Callable[[str], None]] = None,
    stall_timeout: Optional[float] = None,
    total_timeout: Optional[float] = None,
    cancel_event: Optional[threading.Event] = None,
    cwd: Optional[str] = None,
    log_prefix: str = "proc",
    keep_lines: int = 60,
) -> RunResult:
    """Run a command, streaming merged stdout+stderr line by line.

    stall_timeout  - kill the tree if no output line arrives for this long.
    total_timeout  - kill the tree after this many seconds in total.
    cancel_event   - kill the tree as soon as the event is set.
    Never blocks on a pipe held open by an orphaned grandchild.
    """
    result = RunResult()
    try:
        proc = subprocess.Popen(
            list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            stdin=subprocess.DEVNULL, cwd=cwd, **popen_flags(),
        )
    except Exception as e:
        logger.exception("[%s] failed to start: %s", log_prefix, e)
        result.start_error = str(e)
        return result

    logger.debug("[%s] started pid=%s: %s", log_prefix, proc.pid, " ".join(map(str, args)))
    q: "queue.Queue[Optional[str]]" = queue.Queue()

    def reader():
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                q.put(line.rstrip("\r\n"))
        except Exception as e:  # pipe closed under us after a kill
            logger.debug("[%s] reader ended: %s", log_prefix, e)
        finally:
            q.put(None)

    threading.Thread(target=reader, name=f"{log_prefix}-reader", daemon=True).start()

    started = time.monotonic()
    last_activity = started
    last_prog_log = 0.0
    prog: dict[str, str] = {}
    eof = False
    while True:
        try:
            item = q.get(timeout=0.5)
            if item is None:
                eof = True
            else:
                last_activity = time.monotonic()
                if item.strip():
                    if PROGRESS_LINE.match(item):
                        k, _, v = item.partition("=")
                        prog[k] = v
                        if k == "progress" and time.monotonic() - last_prog_log > 5:
                            last_prog_log = time.monotonic()
                            logger.debug("[%s] progress: time=%s frame=%s speed=%s", log_prefix,
                                         prog.get("out_time", "?"), prog.get("frame", "?"), prog.get("speed", "?"))
                    else:
                        result.tail.append(item)
                        del result.tail[:-keep_lines]
                        logger.debug("[%s] %s", log_prefix, item)
                    if on_line:
                        try:
                            on_line(item)
                        except Exception:
                            logger.exception("[%s] on_line callback failed", log_prefix)
        except queue.Empty:
            pass

        now = time.monotonic()
        if cancel_event is not None and cancel_event.is_set():
            result.cancelled = True
            logger.warning("[%s] cancel requested", log_prefix)
            break
        if stall_timeout and (now - last_activity) > stall_timeout and not eof:
            result.stalled = True
            logger.warning("[%s] no output for %.0fs - treating as stalled", log_prefix, stall_timeout)
            break
        if total_timeout and (now - started) > total_timeout:
            result.timed_out = True
            logger.warning("[%s] exceeded total timeout %.0fs", log_prefix, total_timeout)
            break
        if eof:
            break

    if result.stalled or result.timed_out or result.cancelled:
        kill_process_tree(proc)
        result.tail.append(
            "[killed: " + ("cancelled" if result.cancelled else
                           "stalled - no output" if result.stalled else "total timeout") + "]"
        )
    else:
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            logger.warning("[%s] process kept running after closing its output - killing", log_prefix)
            kill_process_tree(proc)
    result.returncode = proc.poll()
    logger.debug("[%s] finished rc=%s stalled=%s timed_out=%s cancelled=%s",
                 log_prefix, result.returncode, result.stalled, result.timed_out, result.cancelled)
    return result


def run_capture(args: Sequence[str], timeout: float = 60, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    """subprocess.run with text capture and a guaranteed tree-kill on timeout."""
    proc = subprocess.Popen(
        list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
        cwd=cwd, **popen_flags(),
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:
            out, err = "", ""
        raise
    return subprocess.CompletedProcess(list(args), proc.returncode, out, err)
