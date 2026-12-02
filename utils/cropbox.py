"""
Pure geometry for the movable / resizable / aspect-locked crop box (no GUI code, unit-testable).

A box is (x, y, w, h) in SOURCE pixels of the frame (not screen pixels). `ratio` is width/height of the crop in
source pixels (1.0 for 1:1, 9/16 for 9:16 ...) or None for a free box.
"""

from __future__ import annotations

PRESETS: dict[str, float | None] = {
    "Free": None, "1:1": 1.0, "4:3": 4 / 3, "3:4": 3 / 4, "16:9": 16 / 9, "9:16": 9 / 16,
    "3:2": 3 / 2, "2:3": 2 / 3, "5:4": 5 / 4, "4:5": 4 / 5, "21:9": 21 / 9, "Original": -1.0,
}
MIN_SIZE = 16


def parse_ratio(text: str) -> float | None:
    """'16:9' / '16/9' / '1.78' -> float; 'free' -> None. Raises ValueError for rubbish."""
    t = (text or "").strip().lower()
    if t in ("", "free"):
        return None
    for sep in (":", "/", "x"):
        if sep in t:
            a, b = t.split(sep, 1)
            a, b = float(a), float(b)
            if a <= 0 or b <= 0:
                raise ValueError("ratio must be positive")
            return a / b
    v = float(t)
    if v <= 0:
        raise ValueError("ratio must be positive")
    return v


def clamp(box, iw: int, ih: int):
    x, y, w, h = box
    w = max(1, min(int(round(w)), iw))
    h = max(1, min(int(round(h)), ih))
    x = max(0, min(int(round(x)), iw - w))
    y = max(0, min(int(round(y)), ih - h))
    return (x, y, w, h)


def fit_ratio(iw: int, ih: int, ratio: float | None, cx: float | None = None, cy: float | None = None, fraction: float = 0.8):
    """Largest box of `ratio` (times `fraction`) that fits the frame, centred on (cx, cy) or the frame centre."""
    if ratio is None:
        w, h = iw * fraction, ih * fraction
    elif ratio < 0:                       # "Original": whole frame
        return (0, 0, iw, ih)
    else:
        w = min(iw, ih * ratio)
        h = w / ratio
        w, h = w * fraction, h * fraction
    cx = iw / 2 if cx is None else cx
    cy = ih / 2 if cy is None else cy
    return clamp((cx - w / 2, cy - h / 2, w, h), iw, ih)


def enforce_ratio(box, iw: int, ih: int, ratio: float | None):
    """Re-shape a box to `ratio` keeping its centre and (as far as possible) its area."""
    if ratio is None or ratio < 0:
        return clamp(box, iw, ih)
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    area = max(1.0, w * h)
    nh = (area / ratio) ** 0.5
    nw = nh * ratio
    if nw > iw:
        nw, nh = iw, iw / ratio
    if nh > ih:
        nh, nw = ih, ih * ratio
    return clamp((cx - nw / 2, cy - nh / 2, nw, nh), iw, ih)


def move(box, dx: float, dy: float, iw: int, ih: int):
    x, y, w, h = box
    return clamp((x + dx, y + dy, w, h), iw, ih)


def resize_corner(box, corner: str, px: float, py: float, iw: int, ih: int, ratio: float | None):
    """Drag a corner ('nw','ne','sw','se') to the point (px, py); the opposite corner stays fixed."""
    x, y, w, h = box
    ax = x + w if "w" in corner else x          # anchor = the opposite corner
    ay = y + h if "n" in corner else y
    px = max(0, min(px, iw))
    py = max(0, min(py, ih))
    nw, nh = abs(px - ax), abs(py - ay)
    sx = -1 if px < ax else 1
    sy = -1 if py < ay else 1
    if ratio is not None and ratio > 0:
        if nw / ratio > nh:
            nh = nw / ratio
        else:
            nw = nh * ratio
        # keep inside the frame while holding the ratio
        max_w = ax if sx < 0 else iw - ax
        max_h = ay if sy < 0 else ih - ay
        if nw > max_w:
            nw, nh = max_w, max_w / ratio
        if nh > max_h:
            nh, nw = max_h, max_h * ratio
    nw, nh = max(MIN_SIZE, nw), max(MIN_SIZE, nh)
    if ratio is not None and ratio > 0 and nw / nh != ratio:
        nh = nw / ratio
    nx = ax if sx > 0 else ax - nw
    ny = ay if sy > 0 else ay - nh
    return clamp((nx, ny, nw, nh), iw, ih)


def resize_edge(box, edge: str, px: float, py: float, iw: int, ih: int):
    """Free-mode edge drag ('n','s','e','w')."""
    x, y, w, h = box
    if edge == "w":
        nx = max(0, min(px, x + w - MIN_SIZE)); return clamp((nx, y, x + w - nx, h), iw, ih)
    if edge == "e":
        return clamp((x, y, max(MIN_SIZE, min(px, iw) - x), h), iw, ih)
    if edge == "n":
        ny = max(0, min(py, y + h - MIN_SIZE)); return clamp((x, ny, w, y + h - ny), iw, ih)
    return clamp((x, y, w, max(MIN_SIZE, min(py, ih) - y)), iw, ih)


def scale(box, factor: float, iw: int, ih: int, ratio: float | None):
    """Grow / shrink about the centre (mouse wheel)."""
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    nw, nh = max(MIN_SIZE, w * factor), max(MIN_SIZE, h * factor)
    if ratio is not None and ratio > 0:
        nh = nw / ratio
    if nw > iw:
        nw, nh = iw, (iw / ratio if ratio and ratio > 0 else nh)
    if nh > ih:
        nh, nw = ih, (ih * ratio if ratio and ratio > 0 else nw)
    return clamp((cx - nw / 2, cy - nh / 2, nw, nh), iw, ih)
