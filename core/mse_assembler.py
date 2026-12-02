"""
Turns the raw chunks captured from the page into one clean, gap-checked
video file and one audio file (still the ORIGINAL YouTube streams - nothing
is re-encoded here).

How it picks the right data:
  * every init segment starts a "group" (a specific quality/codec); chunks
    appended afterwards belong to that group;
  * chunks flagged as ads are dropped;
  * duplicates (same time range appended twice, e.g. after a seek) keep the
    latest copy;
  * the group whose picture size matches the requested quality AND that
    covers [start, end] without gaps is chosen;
  * the gap check is strict: a hole of more than 0.35 s inside the wanted
    range is an error, never silently glued over (accuracy first).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.capture_store import ChunkMeta
from core.container_probe import sniff, size_ok
from core.record_models import RecordError
from utils.logging_setup import get_logger

logger = get_logger()

GAP_TOLERANCE = 0.35


@dataclass
class Group:
    gid: int
    kind: str
    sb: int
    mime: str
    fmt: str
    width: int
    height: int
    init: bytes
    init_hash: str
    chunks: list[ChunkMeta] = field(default_factory=list)
    ad_dropped: int = 0
    unplaced: int = 0
    ad_init_only: bool = True

    def label(self) -> str:
        return f"G{self.gid}[{self.kind} sb{self.sb} {self.fmt} {self.width}x{self.height} {self.mime}]"


@dataclass
class TrackPlan:
    kind: str
    path: str
    fmt: str
    width: int
    height: int
    mime: str
    base: float            # buffered start of the first chunk (media time, seconds)
    end: float             # buffered end of the last chunk
    chunks: int
    bytes: int
    duplicates_dropped: int = 0
    warnings: list[str] = field(default_factory=list)


def load_chunks(capture_dir: Path) -> list[ChunkMeta]:
    out: list[ChunkMeta] = []
    idx = Path(capture_dir) / "index.jsonl"
    if not idx.exists():
        return out
    for line in idx.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(ChunkMeta(**json.loads(line)))
    out.sort(key=lambda c: c.seq)
    return out


def build_groups(capture_dir: Path, chunks: Optional[list[ChunkMeta]] = None) -> list[Group]:
    capture_dir = Path(capture_dir)
    chunks = chunks if chunks is not None else load_chunks(capture_dir)
    files: dict[int, object] = {}

    def read(cm: ChunkMeta) -> bytes:
        f = files.get(cm.sb)
        if f is None:
            f = open(capture_dir / f"sb{cm.sb}.bin", "rb")
            files[cm.sb] = f
        f.seek(cm.offset)
        return f.read(cm.n)

    groups: list[Group] = []
    by_key: dict[tuple[int, str], Group] = {}
    current: dict[int, Group] = {}
    orphans = 0
    try:
        for cm in chunks:
            data = read(cm)
            info = sniff(data)
            if info["init"]:
                h = hashlib.sha1(data).hexdigest()
                key = (cm.sb, h)
                g = by_key.get(key)
                if g is None:
                    g = Group(gid=len(groups) + 1, kind=cm.kind, sb=cm.sb, mime=cm.mime, fmt=info["fmt"],
                              width=info["width"], height=info["height"], init=data, init_hash=h)
                    groups.append(g)
                    by_key[key] = g
                if not cm.ad:
                    g.ad_init_only = False
                current[cm.sb] = g
                continue
            if not info["media"]:
                logger.debug("chunk seq=%d is neither init nor media (ignored)", cm.seq)
                continue
            g = current.get(cm.sb)
            if g is None:
                orphans += 1
                continue
            if cm.ad:
                g.ad_dropped += 1
                continue
            g.ad_init_only = False
            if cm.bs is None or cm.be is None:
                g.unplaced += 1
                continue
            g.chunks.append(cm)
    finally:
        for f in files.values():
            try:
                f.close()  # type: ignore[attr-defined]
            except Exception:
                pass
    if orphans:
        logger.warning("%d media chunk(s) arrived before any init segment and were ignored", orphans)
    return groups


def _merge(intervals: list[tuple[float, float]], tol: float = GAP_TOLERANCE) -> list[list[float]]:
    out: list[list[float]] = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1] + tol:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def covers(group: Group, start: float, end: float) -> bool:
    for s, e in _merge([(c.bs, c.be) for c in group.chunks]):
        if s <= start + 0.05 and e >= end - 0.05:
            return True
    return False


def describe(groups: list[Group], start: float, end: float) -> list[str]:
    lines = []
    for g in groups:
        iv = _merge([(c.bs, c.be) for c in g.chunks])
        span = ", ".join(f"{s:.1f}-{e:.1f}" for s, e in iv[:6]) + (" ..." if len(iv) > 6 else "")
        total = sum(c.n for c in g.chunks)
        lines.append(f"{g.label()} chunks={len(g.chunks)} {total/1048576:.1f} MB ads_dropped={g.ad_dropped} "
                     f"unplaced={g.unplaced} covers_target={covers(g, start, end)} ranges=[{span}]")
    return lines


def select_group(groups: list[Group], kind: str, start: float, end: float, min_height: int = 0) -> Optional[Group]:
    cands = [g for g in groups if g.kind == kind and g.chunks and not g.ad_init_only]
    if not cands:
        return None

    def score(g: Group):
        full = covers(g, start, end)
        total_bytes = sum(c.n for c in g.chunks)
        span = sum(c.be - c.bs for c in g.chunks) or 1.0
        h_ok = size_ok(g.width, g.height, min_height) if kind == "video" else True
        return (full, h_ok, g.height if kind == "video" else 0, total_bytes / span)

    cands.sort(key=score, reverse=True)
    return cands[0]


def build_track(group: Group, capture_dir: Path, out_path: Path, start: float, end: float) -> TrackPlan:
    capture_dir = Path(capture_dir)
    best: dict[int, ChunkMeta] = {}
    dups = 0
    for c in sorted(group.chunks, key=lambda c: c.seq):
        k = int(round(c.bs * 1000))
        if k in best:
            dups += 1
        best[k] = c
    ordered = [best[k] for k in sorted(best)]

    first_i = None
    for i, c in enumerate(ordered):
        if c.bs <= start + 0.05 and c.be > start:
            first_i = i
    if first_i is None:
        raise RecordError(
            f"No {group.kind} data covers the start time {start:.2f}s "
            f"(captured {ordered[0].bs:.2f}-{ordered[-1].be:.2f}s)", kind="coverage",
            details={"kind": group.kind, "start": start})

    chosen = [ordered[first_i]]
    warnings: list[str] = []
    for c in ordered[first_i + 1:]:
        gap = c.bs - chosen[-1].be
        if gap > GAP_TOLERANCE:
            if chosen[-1].be < end:
                raise RecordError(
                    f"{group.kind} has a {gap:.2f}s hole at {chosen[-1].be:.2f}s inside the wanted range "
                    f"(playback stalled or the player skipped data)", kind="gap",
                    details={"kind": group.kind, "at": chosen[-1].be, "gap": gap})
            break
        if gap < -0.5:
            warnings.append(f"overlap of {-gap:.2f}s at {c.bs:.2f}s")
        chosen.append(c)
        if c.be >= end + 1.0 and len(chosen) > 1:
            break
    if chosen[-1].be < end - 0.05:
        raise RecordError(
            f"{group.kind} data ends at {chosen[-1].be:.2f}s but the clip needs {end:.2f}s", kind="coverage",
            details={"kind": group.kind, "end": end, "have": chosen[-1].be})

    total = 0
    src = open(capture_dir / f"sb{group.sb}.bin", "rb")
    try:
        with open(out_path, "wb") as out:
            out.write(group.init)
            total += len(group.init)
            for c in chosen:
                src.seek(c.offset)
                data = src.read(c.n)
                out.write(data)
                total += len(data)
    finally:
        src.close()

    plan = TrackPlan(kind=group.kind, path=str(out_path), fmt=group.fmt, width=group.width, height=group.height,
                     mime=group.mime, base=chosen[0].bs, end=chosen[-1].be, chunks=len(chosen), bytes=total,
                     duplicates_dropped=dups, warnings=warnings)
    logger.info("Assembled %s track: %s chunks=%d %.1f MB media %.3f-%.3fs -> %s",
                group.kind, group.label(), len(chosen), total / 1048576, plan.base, plan.end, out_path)
    return plan
