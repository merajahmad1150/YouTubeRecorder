"""
Tiny byte-level helpers that look at a media chunk and tell what it is:
init segment or media segment, MP4 or WebM, and (for video init segments)
the coded picture size. Used to separate the qualities the player tried
while it was settling, so only the quality you asked for is assembled.
"""

from __future__ import annotations

import struct
from typing import Optional

EBML_HEADER = b"\x1a\x45\xdf\xa3"
WEBM_CLUSTER = b"\x1f\x43\xb6\x75"


def _iter_boxes(data: bytes, start: int = 0, end: Optional[int] = None):
    pos = start
    end = len(data) if end is None else end
    while pos + 8 <= end:
        size, typ = struct.unpack(">I4s", data[pos:pos + 8])
        header = 8
        if size == 1 and pos + 16 <= end:
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header:
            return
        yield typ, pos, header, min(size, end - pos)
        pos += size


def _mp4_video_size(data: bytes) -> tuple[int, int]:
    """Find tkhd inside moov/trak and return (width, height) of the first video-looking track."""
    for typ, pos, hdr, size in _iter_boxes(data):
        if typ != b"moov":
            continue
        for t2, p2, h2, s2 in _iter_boxes(data, pos + hdr, pos + size):
            if t2 != b"trak":
                continue
            for t3, p3, h3, s3 in _iter_boxes(data, p2 + h2, p2 + s2):
                if t3 != b"tkhd":
                    continue
                body = data[p3 + h3:p3 + s3]
                if not body:
                    continue
                version = body[0]
                off = 76 if version == 0 else 88
                if len(body) >= off + 8:
                    w, h = struct.unpack(">II", body[off:off + 8])
                    w >>= 16
                    h >>= 16
                    if w and h:
                        return w, h
    return 0, 0


def _webm_video_size(data: bytes) -> tuple[int, int]:
    head = data[:8192]
    i = head.find(b"\xb0\x82")
    while i >= 0:
        if len(head) >= i + 8 and head[i + 4:i + 6] == b"\xba\x82":
            w = struct.unpack(">H", head[i + 2:i + 4])[0]
            h = struct.unpack(">H", head[i + 6:i + 8])[0]
            if w and h:
                return w, h
        i = head.find(b"\xb0\x82", i + 1)
    return 0, 0


def sniff(data: bytes) -> dict:
    """Return {'fmt','init','media','width','height'} for one appended chunk."""
    out = {"fmt": "unknown", "init": False, "media": False, "width": 0, "height": 0}
    if len(data) < 8:
        return out
    if data[:4] == EBML_HEADER:
        out.update(fmt="webm", init=True)
        out["width"], out["height"] = _webm_video_size(data)
        return out
    if data[:4] == WEBM_CLUSTER:
        out.update(fmt="webm", media=True)
        return out
    types = [t for t, *_ in _iter_boxes(data[:262144])]
    if types:
        out["fmt"] = "mp4"
        if b"moov" in types or b"ftyp" in types:
            out["init"] = True
            out["width"], out["height"] = _mp4_video_size(data)
        if b"moof" in types or b"mdat" in types:
            out["media"] = True
    return out


def size_ok(width: int, height: int, wanted_height: int) -> bool:
    """True if a picture of width x height satisfies the quality label `wanted_height`.
    Ultra-wide videos are cropped by YouTube (a '1080p' stream can be 1920x804), so
    a wide enough picture also counts. Unknown sizes (0) never match a real request."""
    if not wanted_height:
        return True
    if height >= wanted_height * 0.95:
        return True
    return width >= wanted_height * 16 / 9 * 0.95
