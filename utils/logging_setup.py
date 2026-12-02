"""
Logging setup.

Design goals (per spec):
- Every log line is timestamped, down to the millisecond, so a crash is
  fully reconstructable after the fact.
- Nothing is hidden behind "INFO only" — DEBUG level goes to the log file,
  and every subprocess stdout/stderr line is captured and logged too.
- The GUI reads from a thread-safe queue.Queue so log lines can be
  streamed into the on-screen console in real time without blocking
  worker threads.
"""

from __future__ import annotations

import logging
import queue
import sys
import traceback
from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)

_log_queue: "queue.Queue[str]" = queue.Queue()


class QueueHandler(logging.Handler):
    """Pushes formatted log records into a queue.Queue for the GUI console."""

    def __init__(self, q: "queue.Queue[str]"):
        super().__init__()
        self.q = q

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.q.put(msg)
        except Exception:
            pass


def get_log_queue() -> "queue.Queue[str]":
    return _log_queue


def setup_logging(session_name: str | None = None) -> tuple[logging.Logger, Path]:
    """Create a fresh timestamped log file for this run/session and wire up
    both a file handler (DEBUG, everything) and a queue handler (for the
    live GUI console)."""
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    name = session_name or "app"
    log_path = LOG_DIR / f"{ts}_{name}.log"

    logger = logging.getLogger("yt_recorder")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    fmt = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d [%(levelname)-7s] %(threadName)-14s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    q_handler = QueueHandler(_log_queue)
    q_handler.setLevel(logging.DEBUG)
    q_handler.setFormatter(fmt)
    logger.addHandler(q_handler)

    # Also mirror to real stdout (useful when running from a terminal / Git Bash).
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(logging.DEBUG)
    stream_handler.setFormatter(fmt)
    logger.addHandler(stream_handler)

    def excepthook(exc_type, exc_value, exc_tb):
        logger.critical(
            "UNCAUGHT EXCEPTION - application would have crashed silently without this log:\n%s",
            "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
        )
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = excepthook

    logger.info("Logging initialized. Log file: %s", log_path)
    return logger, log_path


def get_logger() -> logging.Logger:
    logger = logging.getLogger("yt_recorder")
    if not logger.handlers:
        setup_logging()
    return logger
