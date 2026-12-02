"""
yt-dlp wrapper for archived / already-recorded YouTube videos.

Responsibilities:
- Fetch metadata (title, duration, available formats/qualities, codecs).
- Method 1: --download-sections extraction over a PADDED window (never the
  full source, never the exact cut) using the "web" player client, which is
  far more stable for deep-offset seeks into long archived livestreams than
  yt-dlp's default client auto-selection.

  BACKGROUND (found 2026-08-10 in logs/2026-08-10_21-36-07_gui.log): a run
  against a 27603s (7h40m) archived livestream, cutting from 16440s, hung
  for 2+ hours with zero output after "[download] Destination: ...". The
  line right before the hang shows yt-dlp had auto-selected the "android_vr"
  player client. That client is currently unstable for exactly this
  scenario (see yt-dlp issues #16150, #15921: repeated re-fetching of
  player API JSON at 0.00B/s with no progress on long/live-archived
  content). Forcing player_client=web avoids that client entirely.
  --force-keyframes-at-cuts was also removed: it forces a decode from a
  preceding keyframe at the cut point, which is extra work exactly at the
  deep offset most likely to be unstable. The exact cut is instead produced
  afterwards by ffmpeg_manager.trim_local_file on the small padded file.

- If the "web" client attempt stalls or fails, one retry is made with the
  "tv" client (also known-stable for this use case) before giving up.
  There is intentionally no "download the full source" fallback anymore -
  that silently violated the requirement to never pull a 7+ hour stream
  just to cut 30 minutes out of it, and it was the thing masking the real
  bug (a 2-hour hang looked like ordinary slow progress).

This module never assumes a zero exit code means success - the caller
(core/downloader.py) always runs FFprobe validation afterward.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.process_utils import run_capture, run_streamed
from utils.logging_setup import get_logger

logger = get_logger()

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ProgressCallback = Callable[[str], None]

# How long yt-dlp is allowed to produce zero new output before we treat it
# as stalled and kill it, instead of waiting indefinitely (this is exactly
# what did NOT happen in the 2-hour hang - fix per the incident above).
STALL_TIMEOUT_SEC = 100

# Order of player-client attempts for Method 1. `None` means "don't pass
# --extractor-args at all" - i.e. let yt-dlp run its own normal multi-client
# cascade. That is tried FIRST because it's the one attempt we have direct
# evidence works: on 2026-08-29, with no override, yt-dlp auto-picked
# "visionos" and successfully opened a valid 7h40m HLS manifest with real
# stream info in a few seconds.
#
# Forcing a single client turned out to be the wrong idea (learned the hard
# way, same day): explicit "web" failed instantly with "Requested format is
# not available" - current YouTube increasingly requires a PO token for web
# client formats, and without a PO token provider plugin installed, yt-dlp
# just has nothing to offer for that client. Explicit "tv" failed with
# "The page needs to be reloaded" - a stale/invalid session token that
# client needs a fresh auth handshake for, which isn't happening here.
# Both are kept as fast-failing secondary attempts (in case the default
# cascade itself fails) since they cost only ~10-20s each when they don't
# work, but neither is trusted as the primary path anymore.
PLAYER_CLIENTS = [None, "tv", "web"]

# Seconds of extra buffer downloaded on each side of the requested
# [start,end] window for Method 1, so the *exact* cut can be made locally
# afterwards (frame-accurate, synced) without ever downloading the full
# source. 45s is comfortably more than one GOP/keyframe interval even on
# unusual encodes, while staying tiny relative to a 7+ hour source.
SECTION_PADDING_SEC = 45


@dataclass
class VideoMetadata:
    title: str
    duration_seconds: int
    is_live: bool
    formats: list = field(default_factory=list)
    best_height: Optional[int] = None
    best_fps: Optional[float] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    raw: dict = field(default_factory=dict)


QUALITY_LADDER = [
    (2160, 60), (2160, None), (1440, 60), (1440, None),
    (1080, 60), (1080, None), (720, 60), (720, None),
    (480, None), (360, None),
]


def _run(args: list[str], timeout: int | None = None) -> subprocess.CompletedProcess:
    logger.debug("Running: %s", " ".join(args))
    return run_capture(args, timeout=timeout or 120)


def fetch_metadata(yt_dlp_path: str, url: str) -> VideoMetadata:
    logger.info("Fetching metadata for %s", url)
    result = _run([yt_dlp_path, "-J", "--no-warnings", "--no-playlist", "--socket-timeout", "30", url], timeout=150)
    if result.returncode != 0:
        raise RuntimeError(f"yt-dlp failed to fetch metadata:\n{result.stderr.strip()[-2000:]}")

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"yt-dlp returned unparseable metadata: {e}")

    duration = int(data.get("duration") or 0)
    is_live = bool(data.get("is_live") or data.get("live_status") == "is_live")
    formats = data.get("formats") or []

    best_v = max(
        (f for f in formats if f.get("vcodec") not in (None, "none")),
        key=lambda f: (f.get("height") or 0, f.get("fps") or 0),
        default=None,
    )
    video_codec = best_v.get("vcodec") if best_v else data.get("vcodec")
    best_height = best_v.get("height") if best_v else data.get("height")
    best_fps = best_v.get("fps") if best_v else data.get("fps")

    best_a = max(
        (f for f in formats if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")),
        key=lambda f: (f.get("abr") or 0),
        default=None,
    )
    audio_codec = best_a.get("acodec") if best_a else data.get("acodec")

    meta = VideoMetadata(
        title=data.get("title") or "video",
        duration_seconds=duration,
        is_live=is_live,
        formats=formats,
        best_height=best_height,
        best_fps=best_fps,
        video_codec=video_codec,
        audio_codec=audio_codec,
        raw=data,
    )
    logger.info(
        "Metadata OK: title=%r duration=%ss live=%s best=%sp%s vcodec=%s acodec=%s",
        meta.title, meta.duration_seconds, meta.is_live, meta.best_height,
        f"{meta.best_fps:.0f}" if meta.best_fps else "", meta.video_codec, meta.audio_codec,
    )
    return meta


def available_qualities(meta: VideoMetadata) -> list[str]:
    """Return quality labels actually present in this video's formats, high to low."""
    heights_fps = set()
    for f in meta.formats:
        h = f.get("height")
        fps = f.get("fps")
        if h:
            heights_fps.add((h, round(fps) if fps and fps > 30 else None))

    labels = ["Best Available"]
    for h, fps in QUALITY_LADDER:
        if fps == 60:
            match = any(hh == h and (ff or 0) >= 50 for hh, ff in heights_fps)
        else:
            match = any(hh == h for hh, ff in heights_fps)
        if match:
            labels.append(f"{h}p{fps if fps else ''}")
    return labels


def _format_selector_for_quality(quality_label: str) -> str:
    """Build the yt-dlp format selector.

    protocol!=m3u8 / protocol!=m3u8_native excludes HLS-delivered formats.
    This matters specifically for long archived livestreams: on 2026-08-29
    a --download-sections request at a ~5 hour offset into a 7 hour archive
    hung indefinitely (confirmed via the stall watchdog) fetching an HLS
    format (399+251), even though metadata/manifest resolution itself was
    fast. YouTube's DASH-delivered formats use a byte-range/sidx index that
    supports jumping straight to an offset; its HLS playlists for long
    post-live archives do not reliably support that, so yt-dlp/ffmpeg end
    up walking the stream instead of seeking it. Excluding m3u8 formats
    forces the format selector onto DASH, which is the seekable one.
    """
    excl = "[protocol!=m3u8][protocol!=m3u8_native]"
    if quality_label == "Best Available" or not quality_label:
        return f"bestvideo{excl}+bestaudio{excl}/best{excl}"
    height = "".join(c for c in quality_label.split("p")[0])
    return f"bestvideo[height<={height}]{excl}+bestaudio{excl}/best[height<={height}]{excl}"


def download_padded_section(
    yt_dlp_path: str,
    url: str,
    start_sec: int,
    end_sec: int,
    quality_label: str,
    out_template: str,
    on_line: Optional[ProgressCallback] = None,
    padding_sec: int = SECTION_PADDING_SEC,
) -> tuple[bool, str, int]:
    """Method 1: download a small PADDED window via --download-sections,
    never the exact cut and never the full source. Tries each client in
    PLAYER_CLIENTS in turn, killing and moving to the next one if a client
    stalls (produces no output for STALL_TIMEOUT_SEC) rather than hanging.

    Returns (success, log_tail, padded_start_sec). padded_start_sec is the
    real offset the downloaded file starts at, which the caller needs to
    compute the residual seek for the local exact trim.
    """
    fmt = _format_selector_for_quality(quality_label)
    padded_start = max(0, start_sec - padding_sec)
    padded_end = end_sec + padding_sec
    section = f"*{padded_start}-{padded_end}"

    last_log = ""
    for client in PLAYER_CLIENTS:
        args = [
            yt_dlp_path, url,
            "-f", fmt,
            "--download-sections", section,
            "--no-playlist",
            "--no-warnings",
            "--merge-output-format", "mkv",
            "-o", out_template,
        ]
        if client is not None:
            args += ["--extractor-args", f"youtube:player_client={client}"]
        client_label = client or "default"
        logger.info("[Method 1] Padded section download (client=%s): %s", client_label, " ".join(args))
        ok, log_tail, stalled = _stream_process(args, on_line, stall_timeout=STALL_TIMEOUT_SEC)
        last_log = log_tail
        if ok:
            return True, log_tail, padded_start
        if stalled:
            logger.warning("[Method 1] client=%s stalled for >%ss with no output, trying next client",
                            client_label, STALL_TIMEOUT_SEC)
            if on_line:
                on_line(f"[stalled] '{client_label}' client produced no output for {STALL_TIMEOUT_SEC}s, "
                         f"switching client and retrying...")
            continue
        # Non-stall failure (e.g. real yt-dlp error) - still worth trying the
        # next client once, since client-specific format/manifest issues are
        # the dominant failure mode here, but don't loop forever.
        continue

    # Last resort: the DASH-only selector may simply not exist for this
    # video/quality (some archives only ever expose HLS). Try once more,
    # default client, WITHOUT the m3u8 exclusion - still watchdog-protected,
    # so worst case this costs one more STALL_TIMEOUT_SEC before a clean
    # failure instead of ever hanging silently.
    fallback_fmt = "bestvideo+bestaudio/best" if (quality_label == "Best Available" or not quality_label) \
        else f"bestvideo[height<={''.join(c for c in quality_label.split('p')[0])}]+bestaudio/best"
    args = [
        yt_dlp_path, url,
        "-f", fallback_fmt,
        "--download-sections", section,
        "--no-playlist",
        "--no-warnings",
        "--merge-output-format", "mkv",
        "-o", out_template,
    ]
    logger.info("[Method 1] Last-resort padded section download (HLS allowed): %s", " ".join(args))
    if on_line:
        on_line("[fallback] DASH-only formats didn't work, allowing HLS as a last resort "
                f"(will still give up after {STALL_TIMEOUT_SEC}s if it stalls)...")
    ok, log_tail, stalled = _stream_process(args, on_line, stall_timeout=STALL_TIMEOUT_SEC)
    if ok:
        return True, log_tail, padded_start
    last_log = log_tail

    return False, last_log, padded_start


def _stream_process(
    args: list[str],
    on_line: Optional[ProgressCallback],
    stall_timeout: Optional[int] = None,
) -> tuple[bool, str, bool]:
    """Run yt-dlp streaming its output. The WHOLE process tree is killed on a stall
    (yt-dlp starts its own ffmpeg child - killing only the parent left ffmpeg holding the
    pipe and the old code hung forever, see logs 2026-08-29_19-12-40 / 19-33-35).
    Returns (success, log_tail, stalled)."""
    res = run_streamed(args, on_line=on_line, stall_timeout=stall_timeout, log_prefix="yt-dlp")
    if res.start_error:
        return False, res.start_error, False
    return res.ok, res.tail_text(10), res.stalled


# --------------------------------------------------------------------------
#  Quality list for the RECORD tab
# --------------------------------------------------------------------------
@dataclass
class QualityOption:
    label: str
    height: int            # 0 = best available
    fps: int = 30
    codecs: tuple = ()
    max_mbps: float = 0.0


def _family(vcodec: str) -> str:
    v = (vcodec or "").lower()
    if v.startswith("avc1") or v.startswith("h264"):
        return "H.264"
    if v.startswith("vp9") or v.startswith("vp09"):
        return "VP9"
    if v.startswith("av01") or v.startswith("av1"):
        return "AV1"
    return v.split(".")[0] or "?"


def quality_options(meta: VideoMetadata) -> list[QualityOption]:
    """Every picture quality YouTube really offers for this video, best first.
    (The list comes from yt-dlp; the player offers the same heights.)"""
    groups: dict[tuple[int, int], dict] = {}
    for f in meta.formats:
        if f.get("vcodec") in (None, "none"):
            continue
        h = int(f.get("height") or 0)
        if h <= 0:
            continue
        proto = str(f.get("protocol") or "")
        if proto.startswith("m3u8") and h >= 144:
            pass  # still a real quality - the player may serve it over DASH
        fps = 60 if (f.get("fps") or 0) >= 50 else 30
        g = groups.setdefault((h, fps), {"codecs": set(), "tbr": 0.0})
        g["codecs"].add(_family(f.get("vcodec") or ""))
        g["tbr"] = max(g["tbr"], float(f.get("tbr") or 0.0))
    opts: list[QualityOption] = []
    for (h, fps) in sorted(groups, reverse=True):
        g = groups[(h, fps)]
        codecs = tuple(sorted(g["codecs"]))
        tag = f"{h}p{60 if fps == 60 else ''}"
        mbps = g["tbr"] / 1000.0
        extra = f"  [{' / '.join(codecs)}]" + (f"  up to {mbps:.1f} Mbps" if mbps else "")
        opts.append(QualityOption(label=tag + extra, height=h, fps=fps, codecs=codecs, max_mbps=mbps))
    if opts:
        top = opts[0]
        opts.insert(0, QualityOption(label=f"Best available  ({top.label.split('  ')[0]})", height=0, fps=top.fps,
                                     codecs=top.codecs))
    else:
        opts.append(QualityOption(label="Best available", height=0))
    return opts
