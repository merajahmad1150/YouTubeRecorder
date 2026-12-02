"""
Receives chunks from the page (via the CDP binding), writes them to disk as
they arrive (so a 30 minute capture never has to fit in RAM) and keeps a
small in-memory index used for live coverage tracking and for assembling.
"""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.container_probe import sniff, size_ok
from utils.logging_setup import get_logger

logger = get_logger()


@dataclass
class ChunkMeta:
    seq: int
    sb: int
    kind: str
    mime: str
    n: int
    offset: int            # byte offset inside sb<id>.bin
    bs: Optional[float]    # buffered start reported by the browser for this chunk
    be: Optional[float]
    vt: float              # player currentTime when appended
    ad: bool
    to: float              # sourceBuffer.timestampOffset
    wall: float
    rh: int = 0            # picture height of the init segment this chunk belongs to (video)
    rw: int = 0            # picture width
    is_init: bool = False


class CaptureStore:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.chunks: list[ChunkMeta] = []
        self.sbs: dict[int, dict] = {}
        self._files: dict[int, "open"] = {}
        self._sizes: dict[int, int] = {}
        self._index = open(self.dir / "index.jsonl", "w", encoding="utf-8")
        self.rec_path = self.dir / "rec.bin"
        self._rec_file = None
        self.rec_chunks = 0
        self.rec_bytes = 0
        self.rec_meta: dict = {}
        self.map_samples: list[tuple[float, float]] = []
        self.total_bytes = 0
        self._cur_height: dict[int, int] = {}
        self._cur_width: dict[int, int] = {}

    # ------------------------------------------------------------------ tap
    def on_message(self, params: dict):
        """Handler for Runtime.bindingCalled (name == __ytr_chunk)."""
        if params.get("name") != "__ytr_chunk":
            return
        try:
            msg = json.loads(params.get("payload", "{}"))
        except Exception:
            logger.warning("bad payload from page ignored")
            return
        t = msg.get("type")
        if t == "sb":
            with self.lock:
                self.sbs[msg["id"]] = {"mime": msg.get("mime"), "kind": msg.get("kind")}
            logger.info("Page created SourceBuffer #%s kind=%s mime=%s", msg["id"], msg.get("kind"), msg.get("mime"))
        elif t == "chunk":
            self._add_chunk(msg)
        elif t == "rec_start":
            self.rec_meta = {"wall0": msg.get("wall"), "vt0": msg.get("vt"), "mime": msg.get("mime")}
            logger.info("Recorder started: %s", self.rec_meta)
        elif t == "rec":
            self._add_rec(msg)
        elif t == "map":
            with self.lock:
                self.map_samples.append((float(msg["mt"]), float(msg["wall"])))

    def _add_chunk(self, msg: dict):
        data = base64.b64decode(msg["b64"])
        sb = int(msg["sb"])
        with self.lock:
            f = self._files.get(sb)
            if f is None:
                f = open(self.dir / f"sb{sb}.bin", "wb")
                self._files[sb] = f
                self._sizes[sb] = 0
            offset = self._sizes[sb]
            f.write(data)
            self._sizes[sb] += len(data)
            self.total_bytes += len(data)
            info = sniff(data)
            if info["init"]:
                self._cur_height[sb] = info["height"]
                self._cur_width[sb] = info["width"]
            cm = ChunkMeta(
                seq=int(msg["seq"]), sb=sb, kind=msg.get("kind", "video"), mime=msg.get("mime", ""),
                n=len(data), offset=offset, bs=msg.get("bs"), be=msg.get("be"),
                vt=float(msg.get("vt", -1)), ad=bool(msg.get("ad")), to=float(msg.get("to") or 0),
                wall=float(msg.get("wall", 0)), rh=self._cur_height.get(sb, 0), rw=self._cur_width.get(sb, 0), is_init=bool(info["init"]),
            )
            self.chunks.append(cm)
            self._index.write(json.dumps(cm.__dict__) + "\n")
            self._index.flush()
        logger.debug("chunk seq=%d sb=%d %s %.2f MB buf=[%s..%s] vt=%.2f ad=%s",
                     cm.seq, sb, cm.kind, len(data) / 1048576,
                     "-" if cm.bs is None else f"{cm.bs:.2f}", "-" if cm.be is None else f"{cm.be:.2f}", cm.vt, cm.ad)

    # ------------------------------------------------------------- coverage
    def coverage(self, kind: str) -> tuple[Optional[float], Optional[float], int, int]:
        """(min buffered start, max buffered end, chunk count, bytes) for non-ad media of `kind`."""
        lo = hi = None
        count = size = 0
        with self.lock:
            for c in self.chunks:
                if c.kind != kind:
                    continue
                count += 1
                size += c.n
                if c.ad or c.bs is None or c.be is None:
                    continue
                lo = c.bs if lo is None else min(lo, c.bs)
                hi = c.be if hi is None else max(hi, c.be)
        return lo, hi, count, size

    def coverage_filtered(self, kind: str, min_height: int, anchor: float):
        """Contiguous captured interval (merged, 0.35 s tolerance) that contains `anchor`,
        counting only non-ad media chunks of an acceptable picture size.
        Returns (lo, hi, chunk_count, bytes); lo/hi are None until `anchor` is covered."""
        ivs: list[tuple[float, float]] = []
        count = size = 0
        with self.lock:
            for c in self.chunks:
                if c.kind != kind or c.is_init or c.ad or c.bs is None or c.be is None:
                    continue
                if kind == "video" and min_height and not size_ok(c.rw, c.rh, min_height):
                    continue
                ivs.append((c.bs, c.be))
                count += 1
                size += c.n
        ivs.sort()
        merged: list[list[float]] = []
        for s, e in ivs:
            if merged and s <= merged[-1][1] + 0.35:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        for s, e in merged:
            if s <= anchor <= e:
                return s, e, count, size
        return None, None, count, size

    def chunk_count(self) -> int:
        with self.lock:
            return len(self.chunks)

    # ------------------------------------------------------- compat recorder
    def _add_rec(self, msg: dict):
        data = base64.b64decode(msg["b64"])
        with self.lock:
            if self._rec_file is None:
                self._rec_file = open(self.rec_path, "wb")
            self._rec_file.write(data)
            self.rec_chunks += 1
            self.rec_bytes += len(data)
            self.total_bytes += len(data)
        logger.debug("rec chunk seq=%s %.2f MB vt=%.2f", msg.get("seq"), len(data) / 1048576, float(msg.get("vt", -1)))

    # ---------------------------------------------------------------- close
    def close(self):
        with self.lock:
            for f in self._files.values():
                try:
                    f.close()
                except Exception:
                    pass
            self._files.clear()
            try:
                self._index.close()
            except Exception:
                pass
            if self._rec_file:
                try:
                    self._rec_file.close()
                except Exception:
                    pass
                self._rec_file = None
