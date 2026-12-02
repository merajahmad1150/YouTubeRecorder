"""
Timestamp parsing / formatting helpers.

Accepts HH:MM:SS, MM:SS, or SS and converts to/from integer seconds.
All internal logic in this app works in whole seconds.
"""

from __future__ import annotations

import re

_TS_RE = re.compile(r"^\d{1,3}(:\d{1,2}){0,2}$")


class TimestampError(ValueError):
    pass


def parse_timestamp(text: str) -> int:
    """Parse HH:MM:SS / MM:SS / SS into total seconds. Raises TimestampError."""
    if text is None:
        raise TimestampError("Empty timestamp")
    text = text.strip()
    if not text:
        raise TimestampError("Empty timestamp")
    if not _TS_RE.match(text):
        raise TimestampError(f"Invalid timestamp format: '{text}' (use HH:MM:SS, MM:SS or SS)")

    parts = [int(p) for p in text.split(":")]
    if len(parts) == 1:
        seconds = parts[0]
    elif len(parts) == 2:
        m, s = parts
        if s >= 60:
            raise TimestampError(f"Seconds value out of range in '{text}'")
        seconds = m * 60 + s
    else:
        h, m, s = parts
        if m >= 60 or s >= 60:
            raise TimestampError(f"Minute/second value out of range in '{text}'")
        seconds = h * 3600 + m * 60 + s

    if seconds < 0:
        raise TimestampError("Negative timestamp not allowed")
    return seconds


_TSF_RE = re.compile(r"^\d{1,3}(:\d{1,2}){0,2}(\.\d{1,3})?$")


def parse_timestamp_f(text: str) -> float:
    """Like parse_timestamp but also accepts fractions of a second: 10:13.5, 1:02:03.25, 73.5 (millisecond precision)."""
    if text is None or not str(text).strip():
        raise TimestampError("Empty timestamp")
    text = str(text).strip().replace(",", ".")
    if not _TSF_RE.match(text):
        raise TimestampError(f"Invalid timestamp format: '{text}' (use HH:MM:SS, MM:SS or SS, optionally with .ms)")
    whole, _, frac = text.partition(".")
    seconds = float(parse_timestamp(whole))
    if frac:
        seconds += float("0." + frac)
    return round(seconds, 3)


def format_timestamp_f(seconds: float) -> str:
    """HH:MM:SS.mmm (for frame-accurate display)."""
    seconds = max(0.0, float(seconds))
    ms = int(round((seconds - int(seconds)) * 1000))
    whole = int(seconds)
    if ms >= 1000:
        whole, ms = whole + 1, 0
    return f"{format_timestamp(whole)}.{ms:03d}"


def format_timestamp(total_seconds: int) -> str:
    """Format integer seconds as HH:MM:SS (always zero-padded, hours can exceed 99)."""
    total_seconds = int(max(0, total_seconds))
    h, rem = divmod(total_seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def validate_range(start_text: str, end_text: str, duration_seconds: int | None = None) -> tuple[int, int]:
    """Validate a start/end timestamp pair. Returns (start_sec, end_sec)."""
    start = parse_timestamp(start_text)
    end = parse_timestamp(end_text)
    if start >= end:
        raise TimestampError("Start time must be earlier than end time")
    if duration_seconds is not None and end > duration_seconds:
        raise TimestampError(
            f"End time ({format_timestamp(end)}) exceeds video duration "
            f"({format_timestamp(duration_seconds)})"
        )
    return start, end
