"""
DIRECT engine - no browser, nothing on screen.

  1. yt-dlp is used ONLY to read the list of streams and their direct URLs
     (a few seconds; it never downloads or seeks anything);
  2. for the chosen video + audio stream the first bytes are read and the
     segment index (MP4 `sidx` / WebM `Cues`) is parsed;
  3. exactly the whole segments that cover [start - pad, end + pad] are
     requested with plain HTTP Range requests (10 MB pieces, like yt-dlp does
     for YouTube) and written behind the stream's init data;
  4. the result is the same pair of "assembled original track" files the
     browser engines produce, so the exact cut, QSV encode and verification
     are shared.

Why this works where ffmpeg/yt-dlp failed: nothing seeks inside a huge remote
file (that is what hung), and no byte position is guessed (that is what cut
mid-fragment) - the stream's own table of contents is read.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from core import sidx as sidxmod
from core import ytdlp_manager
from core.container_probe import size_ok
from core.mse_assembler import TrackPlan
from core.record_models import Cancelled, RecordError, RecordJob
from utils.logging_setup import get_logger

logger = get_logger()

CHUNK_BYTES = 10 * 1024 * 1024       # YouTube throttles bigger single requests
PARALLEL = 3
HEADER_TRIES = (1 << 20, 4 << 20, 16 << 20)
DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/128.0.0.0 Safari/537.36")


# --------------------------------------------------------------------- HTTP
def _headers(fmt: dict, start: int, end: int) -> dict:
    h = {str(k): str(v) for k, v in (fmt.get("http_headers") or {}).items()}
    h.pop("Accept-Encoding", None)
    h.setdefault("User-Agent", DEFAULT_UA)
    h["Range"] = f"bytes={start}-{end}"
    return h


def fetch_range(fmt: dict, start: int, end: int, cancel: threading.Event, timeout: float = 40.0,
                retries: int = 4, on_bytes: Optional[Callable[[int], None]] = None) -> tuple[bytes, Optional[int]]:
    """Return (bytes, total_length_if_known). Retries with back-off on 429/5xx/timeouts.
    v2.2: every retry and every finished piece is logged (size, seconds, MB/s) - the 11-02 log had 49 silent minutes."""
    last = ""
    for attempt in range(retries + 1):
        if cancel.is_set():
            raise Cancelled()
        t0 = time.monotonic()
        counted = 0
        try:
            req = urllib.request.Request(fmt["url"], headers=_headers(fmt, start, end))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status = r.status
                parts: list[bytes] = []
                while True:                      # read in small pieces so progress / speed are live even on a slow link
                    if cancel.is_set():
                        raise Cancelled()
                    piece = r.read(65536)
                    if not piece:
                        break
                    parts.append(piece)
                    counted += len(piece)
                    if on_bytes:
                        on_bytes(len(piece))
                data = b"".join(parts)
                total = None
                cr = r.headers.get("Content-Range", "")
                if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                    total = int(cr.rsplit("/", 1)[1])
                if status == 200 and start > 0:
                    raise RecordError("The server ignored the Range header (sent the whole file).", kind="direct_http")
                dt = max(0.001, time.monotonic() - t0)
                logger.debug("chunk bytes %d-%d: %.2f MB in %.1fs = %.2f MB/s (try %d)", start, end,
                             len(data) / 1048576, dt, len(data) / 1048576 / dt, attempt + 1)
                return data, total
        except urllib.error.HTTPError as e:
            if on_bytes and counted:
                on_bytes(-counted)
            last = f"HTTP {e.code}"
            if e.code in (403, 404, 410):
                raise RecordError(
                    f"The stream URL was refused ({last}). The signed link expired or does not match this connection.",
                    kind="direct_http", details={"code": e.code})
            if e.code == 416:
                raise RecordError(f"Range {start}-{end} is outside the file (HTTP 416).", kind="direct_http")
            wait = min(20, 1.5 * (attempt + 1) ** 2)
            logger.warning("chunk bytes %d-%d: %s after %.1fs - retry %d/%d in %.0fs", start, end, last,
                           time.monotonic() - t0, attempt + 1, retries, wait)
            time.sleep(wait)
        except (RecordError, Cancelled):
            if on_bytes and counted:
                on_bytes(-counted)
            raise
        except Exception as e:  # timeouts, resets
            if on_bytes and counted:
                on_bytes(-counted)
            last = f"{type(e).__name__}: {e}"
            wait = min(10, 1.0 * (attempt + 1))
            logger.warning("chunk bytes %d-%d: %s after %.1fs - retry %d/%d in %.0fs", start, end, last,
                           time.monotonic() - t0, attempt + 1, retries, wait)
            time.sleep(wait)
    raise RecordError(f"Download of bytes {start}-{end} failed after {retries + 1} tries ({last}).", kind="direct_http")


# ------------------------------------------------------------- format choice
def _family(vcodec: str) -> str:
    v = (vcodec or "").lower()
    if v.startswith(("avc1", "h264")):
        return "h264"
    if v.startswith(("vp9", "vp09")):
        return "vp9"
    if v.startswith(("av01", "av1")):
        return "av1"
    return "other"


def pick_formats(formats: list[dict], want_height: int, codec_mode: str, min_height: int = 0,
                 min_strict: bool = True) -> tuple[dict, dict, list[str]]:
    """min_height: the picture is never allowed to be smaller than this (default rule of this app: 1080p). If the video itself
    has nothing that tall, strict mode refuses (so a low-quality result can never be produced by accident).
    codec_mode 'quality' = the stream with the highest bitrate at the chosen height (H.264 or VP9; AV1 only if nothing else)."""
    notes: list[str] = []
    vids = [f for f in formats if f.get("vcodec") not in (None, "none") and f.get("url")
            and str(f.get("protocol")) in ("https", "http") and f.get("ext") in ("mp4", "webm") and f.get("height")]
    auds = [f for f in formats if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
            and f.get("url") and str(f.get("protocol")) in ("https", "http") and f.get("ext") in ("m4a", "webm", "mp4")]
    if not vids or not auds:
        raise RecordError(
            f"No direct (https) video/audio streams were offered ({len(vids)} video, {len(auds)} audio). "
            f"Only HLS/segmented streams exist for this video.", kind="direct_formats")
    heights = sorted({int(f["height"]) for f in vids})
    if min_height:
        if heights[-1] < min_height * 0.95:
            msg = (f"This video offers at most {heights[-1]}p, which is below your {min_height}p minimum. "
                   f"(SETTINGS -> 'Never go below' lets you change the minimum.)")
            if min_strict:
                raise RecordError(msg, kind="quality")
            notes.append(msg)
        elif 0 < want_height < min_height:
            notes.append(f"{want_height}p was requested but the minimum is {min_height}p - using at least {min_height}p")
            want_height = min_height
    if want_height <= 0:
        h = heights[-1]
    else:
        match = [x for x in heights if size_ok(next(int(f.get("width") or 0) for f in vids if int(f["height"]) == x), x, want_height)
                 and x >= want_height * 0.95]
        if match:
            h = min(match, key=lambda x: abs(x - want_height))
        else:
            higher = [x for x in heights if x > want_height]
            h = higher[0] if higher else heights[-1]
            notes.append(f"{want_height}p is not offered as a direct stream; using {h}p")
    cands = [f for f in vids if int(f["height"]) == h]
    mode = codec_mode if codec_mode != "auto" else ("h264" if h <= 1080 else "vp9")
    order = {"h264": ["h264", "vp9", "av1"], "vp9": ["vp9", "av1", "h264"], "any": None, "quality": None}.get(mode)
    if mode == "quality":
        pool = [f for f in cands if _family(f.get("vcodec") or "") in ("h264", "vp9")] or cands
        best = max(pool, key=lambda f: (float(f.get("tbr") or 0), float(f.get("fps") or 0)))
        notes_q = [f"{_family(f.get('vcodec') or '')} {float(f.get('tbr') or 0):.0f} kbps" for f in pool]
        logger.debug("quality mode candidates at %dp: %s", h, ", ".join(notes_q))
    elif order is None:
        best = max(cands, key=lambda f: (float(f.get("tbr") or 0), float(f.get("fps") or 0)))
    else:
        best = None
        for fam in order:
            fc = [f for f in cands if _family(f.get("vcodec") or "") == fam]
            if fc:
                best = max(fc, key=lambda f: (float(f.get("fps") or 0), float(f.get("tbr") or 0)))
                break
        if best is None:
            best = max(cands, key=lambda f: float(f.get("tbr") or 0))
    # audio: highest bitrate; opus (webm) preferred over AAC at similar bitrate
    def is_drc(f):
        return "drc" in str(f.get("format_id") or "").lower() or "drc" in str(f.get("format_note") or "").lower()

    def a_key(f):
        abr = float(f.get("abr") or f.get("tbr") or 0)
        lang_pref = float(f.get("language_preference") or 0)      # yt-dlp marks the original audio track higher
        return (lang_pref, abr + (8 if f.get("ext") == "webm" else 0), 1 if f.get("ext") == "webm" else 0)
    plain = [f for f in auds if not is_drc(f)]
    if plain:
        if len(plain) < len(auds):
            notes.append("skipped the dynamic-range-compressed (DRC) audio variants - they change the sound")
    else:
        notes.append("only DRC audio is offered for this video")
    audio = max(plain or auds, key=a_key)
    return best, audio, notes


# ------------------------------------------------------------------ download
def _load_index(fmt: dict, cancel: threading.Event, status: Callable[[str], None], kind: str):
    last_err = ""
    for tries, size in enumerate(HEADER_TRIES):
        data, total = fetch_range(fmt, 0, size - 1, cancel)
        total = total or fmt.get("filesize") or fmt.get("filesize_approx")
        if not total:
            raise RecordError(f"Could not learn the file size of the {kind} stream.", kind="direct_index")
        total = int(total)
        try:
            idx = sidxmod.parse_index(data, str(fmt.get("ext")), total)
            status(f"  {kind}: itag {fmt.get('format_id')} {fmt.get('ext')} - index OK ({idx.note}); "
                   f"file {total / 1048576:.0f} MB, header read {len(data) / 1024:.0f} KB")
            return idx, data[:idx.init_end], total
        except sidxmod.IndexError_ as e:
            last_err = str(e)
            if "cut off" in last_err or "no 'sidx'" in last_err or "no Cues" in last_err:
                if tries + 1 < len(HEADER_TRIES) and len(data) >= size:
                    continue
            raise RecordError(f"Could not read the segment index of the {kind} stream: {last_err}", kind="direct_index")
    raise RecordError(f"Could not read the segment index of the {kind} stream: {last_err}", kind="direct_index")


def _download_span(fmt: dict, first: int, last_excl: int, out, cancel: threading.Event,
                   on_bytes: Callable[[int], None]) -> int:
    """Download [first, last_excl) in CHUNK_BYTES pieces (PARALLEL at a time) and write them in order."""
    ranges = []
    pos = first
    while pos < last_excl:
        end = min(pos + CHUNK_BYTES, last_excl) - 1
        ranges.append((pos, end))
        pos = end + 1
    written = 0
    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        window: list = []
        it = iter(ranges)

        def submit_next():
            try:
                a, b = next(it)
            except StopIteration:
                return False
            window.append((a, b, pool.submit(fetch_range, fmt, a, b, cancel, 40.0, 4, on_bytes)))
            return True
        for _ in range(PARALLEL):
            submit_next()
        while window:
            a, b, fut = window.pop(0)
            data, _ = fut.result()
            if len(data) != b - a + 1:
                raise RecordError(f"Short read for bytes {a}-{b}: got {len(data)}", kind="direct_http")
            out.write(data)
            written += len(data)
            submit_next()
    return written


def _get_formats(job: RecordJob, status: Callable[[str], None], refresh: bool = False):
    """Stream list: self-test streams, the list read earlier by CHECK VIDEO (saves a 10-25 s yt-dlp call), or a fresh read."""
    if job.direct_override:
        status("Direct engine: using the supplied test streams (self-test).")
        return [job.direct_override["video"], job.direct_override["audio"]], None
    if job.formats_override and not refresh:
        status(f"Direct engine: using the stream list from CHECK VIDEO ({len(job.formats_override)} formats) - no second yt-dlp call.")
        return job.formats_override, None
    if not job.yt_dlp:
        raise RecordError("yt-dlp is needed to list the stream URLs (set its path in SETTINGS).", kind="direct_formats")
    status("Direct engine: asking yt-dlp for the stream URLs (a few seconds, nothing is downloaded)...")
    try:
        meta = ytdlp_manager.fetch_metadata(job.yt_dlp, job.url)
    except Exception as e:
        raise RecordError(f"yt-dlp could not read the video: {str(e)[-400:]}", kind="direct_formats")
    if meta.is_live:
        raise RecordError("The video is still LIVE - the direct engine only handles finished videos.", kind="direct_formats")
    if meta.duration_seconds and job.end_sec > meta.duration_seconds + 1:
        raise RecordError("The end time is beyond the end of the video.", kind="input")
    return meta.formats, meta


def build_plan(job: RecordJob, status: Callable[[str], None], cancel: threading.Event, need_audio: bool = True) -> dict:
    """Pick the streams, read their segment indexes and work out exactly which bytes are needed. Downloads only
    the first ~1 MB of each stream (header). This is also what the SIMULATE button runs."""
    pad_start = max(0.0, job.start_sec - job.pad_before)
    pad_end = job.end_sec + job.pad_after
    formats, _meta = _get_formats(job, status)
    vfmt, afmt, notes = pick_formats(formats, job.quality_height, job.codec_mode, getattr(job, "min_height", 0),
                                     getattr(job, "min_height_strict", True))
    for n in notes:
        status("WARNING: " + n)
    status(f"Chosen streams: VIDEO itag {vfmt.get('format_id')} {vfmt.get('width')}x{vfmt.get('height')} "
           f"{vfmt.get('fps')}fps {vfmt.get('vcodec')} {vfmt.get('ext')} ~{float(vfmt.get('tbr') or 0):.0f} kbps"
           + (f" | AUDIO itag {afmt.get('format_id')} {afmt.get('acodec')} {afmt.get('ext')} "
              f"~{float(afmt.get('abr') or afmt.get('tbr') or 0):.0f} kbps" if need_audio else " | (audio not needed)"))
    status("Reading each stream's segment index...")
    todo: dict[str, tuple] = {}
    total_bytes = 0
    t_hdr = time.monotonic()
    hdr_bytes = 0
    for kind, fmt in (("video", vfmt),) + ((("audio", afmt),) if need_audio else ()):
        try:
            idx, init, total = _load_index(fmt, cancel, status, kind)
        except RecordError as e:
            if e.kind == "direct_http" and job.formats_override and not job.direct_override:
                status(f"The saved stream link was refused ({e}) - asking yt-dlp for fresh links once...")
                job.formats_override = None
                return build_plan(job, status, cancel, need_audio)
            raise
        hdr_bytes += len(init)
        segs = idx.covering(pad_start, pad_end)
        if not segs or segs[0].start > job.start_sec + 0.05 or segs[-1].end < job.end_sec - 0.05:
            have = (idx.segments[0].start, idx.segments[-1].end) if idx.segments else (0, 0)
            raise RecordError(f"The {kind} index does not cover {job.start_sec:.1f}-{job.end_sec:.1f}s "
                              f"(stream spans {have[0]:.1f}-{have[1]:.1f}s).", kind="direct_index")
        first, last = segs[0].offset, segs[-1].offset + segs[-1].size
        todo[kind] = (fmt, idx, init, segs, first, last)
        total_bytes += last - first
        status(f"  {kind}: {len(segs)} segments {segs[0].start:.2f}-{segs[-1].end:.2f}s = {(last - first) / 1048576:.1f} MB to fetch")
    return {"vfmt": vfmt, "afmt": afmt if need_audio else None, "notes": notes, "todo": todo, "total_bytes": total_bytes,
            "header_seconds": time.monotonic() - t_hdr, "need_audio": need_audio}


def execute_plan(job: RecordJob, plan: dict, work_dir: Path, status: Callable[[str], None],
                 progress: Callable[[float, str], None], cancel: threading.Event):
    t0 = time.monotonic()
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    todo, total_bytes = plan["todo"], plan["total_bytes"]
    vfmt, afmt, notes = plan["vfmt"], plan["afmt"], plan["notes"]
    plans: dict[str, TrackPlan] = {}
    state = {"done": 0, "last_log": t0, "last_bytes": 0, "last_move": t0}

    def on_bytes(n: int):
        now = time.monotonic()
        state["done"] += n
        state["last_move"] = now
        progress(min(1.0, state["done"] / max(1, total_bytes)), "capturing")
        if now - state["last_log"] >= 5.0:
            speed = (state["done"] - state["last_bytes"]) / (now - state["last_log"])
            left = (total_bytes - state["done"]) / max(1.0, speed)
            status(f"Download {state['done'] / 1048576:.1f}/{total_bytes / 1048576:.1f} MB "
                   f"({100 * state['done'] / max(1, total_bytes):.0f}%)  {speed / 1048576:.2f} MB/s  "
                   f"elapsed {now - t0:.0f}s  ETA {left:.0f}s")
            state["last_log"], state["last_bytes"] = now, state["done"]

    watchdog_stop = threading.Event()

    def watchdog():      # says so (in the log and on screen) when nothing arrives for a while
        while not watchdog_stop.wait(15):
            idle = time.monotonic() - state["last_move"]
            if idle > 30:
                status(f"WARNING: no data received for {idle:.0f}s (waiting / retrying) - "
                       f"{state['done'] / 1048576:.1f}/{total_bytes / 1048576:.1f} MB so far")

    threading.Thread(target=watchdog, name="dl-watchdog", daemon=True).start()
    status(f"Downloading {total_bytes / 1048576:.1f} MB (whole segments only, {PARALLEL} parallel 10 MB requests)...")
    try:
        for kind in ("video", "audio"):
            if kind not in todo:
                continue
            fmt, idx, init, segs, first, last = todo[kind]
            path = work_dir / f"{kind}_track.bin"
            t_kind = time.monotonic()
            with open(path, "wb") as out:
                out.write(init)
                got = _download_span(fmt, first, last, out, cancel, on_bytes)
            plans[kind] = TrackPlan(
                kind=kind, path=str(path), fmt=idx.fmt, width=int(fmt.get("width") or 0), height=int(fmt.get("height") or 0),
                mime=str(fmt.get("vcodec") if kind == "video" else fmt.get("acodec")), base=segs[0].start, end=segs[-1].end,
                chunks=len(segs), bytes=len(init) + got)
            logger.info("Direct %s track written: %s (%.1f MB) %.3f-%.3fs in %.1fs", kind, path, (len(init) + got) / 1048576,
                        segs[0].start, segs[-1].end, time.monotonic() - t_kind)
    finally:
        watchdog_stop.set()
    progress(1.0, "capture done")
    outcome = {"engine": "direct", "browser": None, "level": None, "height": int(vfmt.get("height") or 0),
               "warnings": notes, "capture_seconds": round(time.monotonic() - t0, 1),
               "video_itag": vfmt.get("format_id"), "audio_itag": afmt.get("format_id") if afmt else None,
               "downloaded_mb": round(total_bytes / 1048576, 1),
               "avg_mb_per_s": round(total_bytes / 1048576 / max(0.1, time.monotonic() - t0), 2)}
    status(f"Direct download finished in {outcome['capture_seconds']}s (average {outcome['avg_mb_per_s']} MB/s).")
    return outcome, plans["video"], plans.get("audio")


def run_direct_capture(job: RecordJob, work_dir: Path, status: Callable[[str], None],
                       progress: Callable[[float, str], None], cancel: threading.Event, need_audio: bool = True):
    """Returns (outcome, video TrackPlan, audio TrackPlan or None)."""
    plan = build_plan(job, status, cancel, need_audio)
    return execute_plan(job, plan, work_dir, status, progress, cancel)


def describe_formats(formats: list[dict]) -> str:
    return json.dumps([{k: f.get(k) for k in ("format_id", "ext", "protocol", "vcodec", "acodec", "height", "tbr")} for f in formats])
