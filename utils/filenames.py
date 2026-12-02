"""
Filename helpers.

File/folder names created by this app are ASCII / Roman-script only (Native Urdu/Hindi/Arabic script in a
filename crashes subprocess calls to ffmpeg on Windows). A name typed in native script is transliterated to
Roman letters (rough - see utils/translit.py); anything that still cannot be represented is dropped.

v2.2: the name you type is the file name (spaces kept, e.g. "Bhardo Jholi Meri Ya Muhammad.mkv"); an existing
file is never overwritten - a " (2)" suffix is added instead.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import Path

from utils.translit import has_non_latin, to_roman

_ILLEGAL_WIN_CHARS = r'<>:"/\\|?*'
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def strip_to_ascii(text: str) -> str:
    """Roman transliteration of Urdu/Arabic/Hindi script first, then drop whatever is still non-ASCII."""
    if not text:
        return ""
    if has_non_latin(text):
        text = to_roman(text)
    normalized = unicodedata.normalize("NFKD", text)
    return normalized.encode("ascii", "ignore").decode("ascii")


def sanitize_filename(name: str, max_length: int = 120, keep_spaces: bool = False) -> str:
    """Make a string safe to use as a Windows filename component."""
    name = strip_to_ascii(name)
    for ch in _ILLEGAL_WIN_CHARS:
        name = name.replace(ch, "")
    name = re.sub(r"[\x00-\x1f]", "", name)
    if keep_spaces:
        name = re.sub(r"\s+", " ", name.strip())
    else:
        name = re.sub(r"\s+", "_", name.strip())
        name = re.sub(r"_+", "_", name)
    name = name.strip("._ ")
    if not name:
        name = "output"
    if name.upper() in _RESERVED_NAMES:
        name = f"_{name}"
    return name[:max_length].rstrip("._ ")


def unique_path(path: Path) -> Path:
    """Return `path`, or `name (2).ext`, `name (3).ext` ... if it already exists (nothing is ever overwritten)."""
    path = Path(path)
    if not path.exists() and not Path(str(path) + ".report.json").exists():
        return path
    n = 2
    while True:
        cand = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not cand.exists() and not Path(str(cand) + ".report.json").exists():
            return cand
        n += 1


def build_output_filename(title: str | None, start_hms: str, end_hms: str, ext: str, prefix: str | None = None,
                          custom_name: str | None = None) -> str:
    """
    custom_name given  -> "<prefix> <custom name>.<ext>"              e.g. Bhardo Jholi Meri Ya Muhammad.mkv
    no custom name     -> "<title>_<HH-MM-SS>_to_<HH-MM-SS>.<ext>"    (clip positions inside the video, no calendar date)
    """
    ext = ext.lstrip(".")
    if custom_name and custom_name.strip():
        base = sanitize_filename(custom_name, keep_spaces=True)
        if prefix:
            base = sanitize_filename(prefix, keep_spaces=True) + " " + base
        return f"{base}.{ext}"
    parts = []
    if prefix:
        parts.append(sanitize_filename(prefix))
    parts.append(sanitize_filename(title) if title else "clip")
    parts.append(f"{start_hms.replace(':', '-')}_to_{end_hms.replace(':', '-')}")
    return "_".join(p for p in parts if p) + f".{ext}"
