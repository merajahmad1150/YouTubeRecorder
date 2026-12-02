"""
Exact segment indexes for YouTube's DASH files - the piece that makes a
browserless, seek-free clip download possible.

Every YouTube DASH file (itag 137/399/248/251/140 ...) carries a table of
contents of its own segments:
  * MP4 (H.264 / AV1 / AAC): the `sidx` box - for every segment its byte size,
    duration and whether it starts with a keyframe (SAP).
  * WebM (VP9 / Opus): the `Cues` element - for every cluster its start time and
    its byte position.
With that table the byte range of ANY time span is known exactly, so only
whole segments are requested (plain HTTP Range, the thing that always worked)
and nothing ever has to seek inside a multi-gigabyte remote file.

The earlier hand-made attempt guessed byte positions from "bytes per second"
and cut mid-fragment; this does not guess - it reads the table.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional


class IndexError_(RuntimeError):
    pass


@dataclass
class Segment:
    start: float        # seconds on the stream's own timeline
    duration: float
    offset: int         # absolute byte offset in the file
    size: int
    keyframe: bool = True

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass
class SegmentIndex:
    fmt: str                          # 'mp4' | 'webm'
    init_end: int                     # bytes [0, init_end) are the init segment (without the index)
    segments: list[Segment] = field(default_factory=list)
    timescale: int = 1000
    note: str = ""

    def covering(self, t0: float, t1: float) -> list[Segment]:
        """Whole segments that cover [t0, t1] (first one starts at/before t0, last ends at/after t1)."""
        if not self.segments:
            return []
        first = 0
        for i, s in enumerate(self.segments):
            if s.start <= t0 + 1e-6:
                first = i
            else:
                break
        out: list[Segment] = []
        for s in self.segments[first:]:
            out.append(s)
            if s.end >= t1 - 1e-6:
                break
        return out


# ----------------------------------------------------------------------- MP4
def _u32(b: bytes, o: int) -> int:
    return struct.unpack_from(">I", b, o)[0]


def _u64(b: bytes, o: int) -> int:
    return struct.unpack_from(">Q", b, o)[0]


def parse_mp4_index(data: bytes, total_length: Optional[int] = None) -> SegmentIndex:
    """`data` = the first N bytes of the file (must include ftyp, moov and the sidx box)."""
    pos = 0
    moov_end = 0
    sidx_boxes: list[tuple[int, int]] = []
    while pos + 8 <= len(data):
        size = _u32(data, pos)
        typ = data[pos + 4:pos + 8]
        hdr = 8
        if size == 1:
            if pos + 16 > len(data):
                break
            size = _u64(data, pos + 8)
            hdr = 16
        elif size == 0:
            size = (total_length or len(data)) - pos
        if size < hdr:
            raise IndexError_(f"corrupt MP4 box '{typ!r}' at {pos}")
        if typ == b"moov":
            moov_end = pos + size
        if typ == b"sidx":
            sidx_boxes.append((pos, size))
        if typ in (b"moof", b"mdat"):
            break  # media started: the index (if any) must have come before
        pos += size
    if not sidx_boxes:
        raise IndexError_("no 'sidx' box before the first media fragment (file has no segment index)")
    if sidx_boxes[-1][0] + sidx_boxes[-1][1] > len(data):
        raise IndexError_("the sidx box is cut off - need more header bytes")

    first_sidx = sidx_boxes[0][0]
    segs: list[Segment] = []
    timescale = 1
    for (p, size) in sidx_boxes:
        body = data[p + 8:p + size]
        version = body[0]
        o = 4
        o += 4  # reference_ID
        timescale = _u32(body, o)
        o += 4
        if version == 0:
            ept = _u32(body, o)
            first_offset = _u32(body, o + 4)
            o += 8
        else:
            ept = _u64(body, o)
            first_offset = _u64(body, o + 8)
            o += 16
        o += 2  # reserved
        count = struct.unpack_from(">H", body, o)[0]
        o += 2
        anchor = p + size + first_offset
        t = ept
        for _ in range(count):
            word = _u32(body, o)
            dur = _u32(body, o + 4)
            sap = _u32(body, o + 8)
            o += 12
            ref_type = word >> 31
            ref_size = word & 0x7FFFFFFF
            if ref_type == 1:
                raise IndexError_("hierarchical sidx (index of indexes) is not supported")
            segs.append(Segment(start=t / timescale, duration=dur / timescale, offset=anchor,
                                size=ref_size, keyframe=bool(sap >> 31)))
            anchor += ref_size
            t += dur
    return SegmentIndex(fmt="mp4", init_end=first_sidx, segments=segs, timescale=timescale,
                        note=f"{len(segs)} segments from sidx, moov ends at {moov_end}")


# ---------------------------------------------------------------------- WebM
EBML_IDS = {
    0x1A45DFA3: "EBML", 0x18538067: "Segment", 0x114D9B74: "SeekHead", 0x1549A966: "Info",
    0x2AD7B1: "TimecodeScale", 0x4489: "Duration", 0x1654AE6B: "Tracks", 0x1C53BB6B: "Cues",
    0x1F43B675: "Cluster", 0xBB: "CuePoint", 0xB3: "CueTime", 0xB7: "CueTrackPositions",
    0xF7: "CueTrack", 0xF1: "CueClusterPosition", 0xEC: "Void",
}


def _read_id(b: bytes, o: int) -> tuple[int, int]:
    first = b[o]
    length = 1
    mask = 0x80
    while length <= 4 and not (first & mask):
        length += 1
        mask >>= 1
    if length > 4:
        raise IndexError_("bad EBML element id")
    return int.from_bytes(b[o:o + length], "big"), length


def _read_size(b: bytes, o: int) -> tuple[Optional[int], int]:
    first = b[o]
    length = 1
    mask = 0x80
    while length <= 8 and not (first & mask):
        length += 1
        mask >>= 1
    if length > 8:
        raise IndexError_("bad EBML size")
    value = first & (mask - 1)
    for i in range(1, length):
        value = (value << 8) | b[o + i]
    unknown = value == (1 << (7 * length)) - 1
    return (None if unknown else value), length


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


def parse_webm_index(data: bytes, total_length: Optional[int] = None) -> SegmentIndex:
    """`data` = the first N bytes of the WebM file (EBML header .. Cues, up to the first Cluster)."""
    o = 0
    eid, il = _read_id(data, o)
    if eid != 0x1A45DFA3:
        raise IndexError_("not a WebM/Matroska file (no EBML header)")
    size, sl = _read_size(data, o + il)
    o += il + sl + (size or 0)
    eid, il = _read_id(data, o)
    if eid != 0x18538067:
        raise IndexError_("no Segment element after the EBML header")
    ssize, sl = _read_size(data, o + il)
    seg_data = o + il + sl
    pos = seg_data
    timescale_ns = 1_000_000
    cues_start = cues_end = None
    first_cluster = None
    cue_points: list[tuple[int, int]] = []  # (time ticks, cluster position relative to segment data)
    while pos + 2 < len(data):
        try:
            cid, il = _read_id(data, pos)
            csize, sl = _read_size(data, pos + il)
        except (IndexError, IndexError_):
            break
        body = pos + il + sl
        if cid == 0x1F43B675:
            first_cluster = pos
            break
        if csize is None:
            break
        if cid == 0x1549A966:  # Info
            p = body
            while p < body + csize:
                iid, iil = _read_id(data, p)
                isz, isl = _read_size(data, p + iil)
                if iid == 0x2AD7B1:
                    timescale_ns = _uint(data[p + iil + isl:p + iil + isl + isz])
                p += iil + isl + (isz or 0)
        elif cid == 0x1C53BB6B:  # Cues
            cues_start = pos
            if body + csize > len(data):
                raise IndexError_("the Cues element is cut off - need more header bytes")
            cues_end = body + csize
            p = body
            while p < cues_end:
                pid, pil = _read_id(data, p)
                psz, psl = _read_size(data, p + pil)
                if pid == 0xBB:  # CuePoint
                    ctime = None
                    cpos = None
                    q = p + pil + psl
                    qend = q + psz
                    while q < qend:
                        qid, qil = _read_id(data, q)
                        qsz, qsl = _read_size(data, q + qil)
                        if qid == 0xB3:
                            ctime = _uint(data[q + qil + qsl:q + qil + qsl + qsz])
                        elif qid == 0xB7:
                            r = q + qil + qsl
                            rend = r + qsz
                            while r < rend:
                                rid, ril = _read_id(data, r)
                                rsz, rsl = _read_size(data, r + ril)
                                if rid == 0xF1 and cpos is None:
                                    cpos = _uint(data[r + ril + rsl:r + ril + rsl + rsz])
                                r += ril + rsl + rsz
                        q += qil + qsl + qsz
                    if ctime is not None and cpos is not None:
                        cue_points.append((ctime, cpos))
                p += pil + psl + (psz or 0)
        pos = body + csize
    if not cue_points:
        raise IndexError_("no Cues in the WebM header (file has no segment index in the first bytes)")
    cue_points.sort()
    init_end = cues_start if cues_start is not None else (first_cluster or 0)
    if first_cluster is not None:
        init_end = min(init_end, first_cluster)
    segs: list[Segment] = []
    for i, (ticks, rel) in enumerate(cue_points):
        start = ticks * timescale_ns / 1e9
        offset = seg_data + rel
        if i + 1 < len(cue_points):
            end_t = cue_points[i + 1][0] * timescale_ns / 1e9
            size_b = seg_data + cue_points[i + 1][1] - offset
        else:
            end_t = start  # unknown until total duration is known
            size_b = (total_length - offset) if total_length else 0
        segs.append(Segment(start=start, duration=max(0.0, end_t - start), offset=offset, size=size_b))
    if segs and total_length is None:
        raise IndexError_("total file length is required to size the last WebM cluster")
    if len(segs) >= 2 and segs[-1].duration == 0:
        segs[-1].duration = segs[-2].duration  # last cluster: assume the typical length
    return SegmentIndex(fmt="webm", init_end=init_end, segments=segs, timescale=1000,
                        note=f"{len(segs)} clusters from Cues, timecode scale {timescale_ns} ns")


def parse_index(data: bytes, ext: str, total_length: Optional[int]) -> SegmentIndex:
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return parse_webm_index(data, total_length)
    return parse_mp4_index(data, total_length)
