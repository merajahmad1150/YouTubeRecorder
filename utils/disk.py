"""Disk space estimation / protection before starting a download or recording."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class DiskCheck:
    ok: bool
    estimated_bytes: int
    available_bytes: int
    message: str


# Rough bitrate estimates (bytes/sec) by quality label, used only for the
# pre-flight "do we probably have enough room" warning - not exact.
_BITRATE_ESTIMATES_BPS = {
    "2160p60": 45_000_000, "2160p": 35_000_000,
    "1440p60": 24_000_000, "1440p": 16_000_000,
    "1080p60": 12_000_000, "1080p": 8_000_000,
    "720p60": 7_000_000, "720p": 5_000_000,
    "480p": 2_500_000, "360p": 1_200_000,
    "Best Available": 16_000_000,
}


def estimate_size_bytes(quality_label: str, duration_seconds: int) -> int:
    bitrate_bps = _BITRATE_ESTIMATES_BPS.get(quality_label, 12_000_000)
    return int((bitrate_bps / 8) * duration_seconds)


def check_disk_space(
    output_dir: str,
    quality_label: str,
    duration_seconds: int,
    safety_margin: float = 1.25,
) -> DiskCheck:
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(output_dir)
    estimated = int(estimate_size_bytes(quality_label, duration_seconds) * safety_margin)
    ok = usage.free > estimated
    est_gb = estimated / 1_073_741_824
    free_gb = usage.free / 1_073_741_824
    if ok:
        msg = f"Estimated size ~{est_gb:.2f} GB, available {free_gb:.2f} GB - OK"
    else:
        msg = (
            f"WARNING: estimated required space ~{est_gb:.2f} GB exceeds "
            f"available {free_gb:.2f} GB on {output_dir}"
        )
    return DiskCheck(ok=ok, estimated_bytes=estimated, available_bytes=usage.free, message=msg)


def check_output_writable(output_dir: str) -> tuple[bool, str]:
    try:
        p = Path(output_dir)
        p.mkdir(parents=True, exist_ok=True)
        test_file = p / ".write_test.tmp"
        test_file.write_text("ok", encoding="utf-8")
        test_file.unlink()
        return True, "Output folder is writable"
    except Exception as e:
        return False, f"Output folder is not writable: {e}"
