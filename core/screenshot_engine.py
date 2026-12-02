"""
BEST-SCREENSHOT finder (v2.3).

  1. the video part [start-pad .. end+pad] is fetched with the DIRECT engine (video track only, best quality, never below the
     minimum height, default 1080p);
  2. ONE decoding pass over the chosen range, EVERY native frame (long ranges: every n-th, never more than ~4500 frames):
        sharpness (variance of the Laplacian), shake / motion, exposure, key-frame flag, a tiny thumbnail (so the shots are
        different from each other) and - when the face model is available - a FACE rating from MediaPipe Face Landmarker
        (eyes open, natural / pleasant expression, mouth not mid-word, looking at the camera, face sharp, face fully in frame);
  3. each frame gets a score; the best frames that differ from each other in time AND picture are chosen
     (at least `min_count`, at most `max_count`), people with a good face first;
  4. ONE more decoding pass saves all chosen frames at full native resolution as lossless PNG (no scaling, no aspect change),
     optionally cropped with the crop box (exact source pixels).

Everything is logged (per-shot scores, rejected counts, timings). Steps run one after the other.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from core import clip_builder, direct_engine, face_scorer
from core.process_utils import kill_process_tree, popen_flags, run_capture
from core.record_models import Cancelled, RecordError, ShotJob, ShotResult
from utils.filenames import sanitize_filename, unique_path
from utils.logging_setup import get_logger
from utils.timestamps import format_timestamp_f

logger = get_logger()

AW = 960                     # analysis width (the saved pictures are always native size)
_SHOWINFO = re.compile(r"pts_time:\s*(-?[\d.]+).*?\btype:(\w)")


def _np():
    try:
        import numpy as np
        return np
    except ImportError as e:
        raise RecordError("The screenshot finder needs numpy. Close the app and start it again with "
                          "Start_YouTubeRecorder.bat (it installs numpy), or run: uv pip install numpy", kind="input") from e


def get_face_scorer(job: ShotJob, status: Callable[[str], None]):
    """FaceScorer or None. (A function so tests can replace it.)"""
    if not job.use_faces:
        status("Face analysis is switched off for this job.")
        return None
    return face_scorer.create_face_scorer(Path(job.models_dir or "models"), status)


# ------------------------------------------------------------------ frame reader
def _decode_rgb(ffmpeg: str, track: str, vf: str, pre_input: list[str], cancel: threading.Event,
                on_frame: Callable[[object, int], None], tag: str, W: int, H: int,
                progress: Optional[Callable[[float], None]] = None, expect: int = 0) -> list[tuple[float, str]]:
    """ffmpeg -> raw RGB frames on stdout, `showinfo` lines (exact pts + picture type) on stderr.
    Returns [(pts_time, type)] aligned with the frames passed to on_frame(rgb_array, index)."""
    np = _np()
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "info", "-copyts", *pre_input, "-i", track, "-an", "-sn",
           "-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    logger.debug("[%s] ffmpeg: %s", tag, " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, **popen_flags())
    infos: list[tuple[float, str]] = []
    err_tail: list[str] = []

    def read_err():
        for raw in iter(proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            m = _SHOWINFO.search(line) if "Parsed_showinfo" in line else None
            if m:
                infos.append((float(m.group(1)), m.group(2)))
            else:
                err_tail.append(line)
                del err_tail[:-30]
                logger.debug("[%s] %s", tag, line)

    t = threading.Thread(target=read_err, name=f"{tag}-err", daemon=True)
    t.start()
    size = W * H * 3
    n = 0
    try:
        while True:
            if cancel.is_set():
                kill_process_tree(proc)
                raise Cancelled()
            buf = proc.stdout.read(size)
            while buf is not None and 0 < len(buf) < size:
                more = proc.stdout.read(size - len(buf))
                if not more:
                    break
                buf += more
            if not buf or len(buf) < size:
                break
            on_frame(np.frombuffer(buf, dtype=np.uint8).reshape(H, W, 3), n)
            n += 1
            if progress and expect and n % 20 == 0:
                progress(min(1.0, n / expect))
        proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            kill_process_tree(proc)
    t.join(timeout=10)
    if proc.returncode not in (0, None) and n == 0:
        raise RecordError(f"ffmpeg could not decode the video track ({tag}, code {proc.returncode}):\n" + "\n".join(err_tail[-8:]),
                          kind="ffmpeg")
    if len(infos) < n:
        logger.warning("[%s] %d frames but only %d showinfo lines", tag, n, len(infos))
        infos += [(infos[-1][0] if infos else 0.0, "?")] * (n - len(infos))
    return infos[:n]


# ----------------------------------------------------------------- measurements
def _bins(n: int, parts: int):
    import numpy as np
    edges = np.linspace(0, n, parts + 1).astype(int)
    return edges[:-1], np.maximum(1, np.diff(edges))


class _Feat:
    """Per-frame measurements collected while decoding. `scorer` (optional) rates faces on every `stride`-th frame."""

    def __init__(self, W: int, H: int, scorer=None, stride: int = 1):
        np = _np()
        self.np, self.W, self.H, self.scorer, self.stride = np, W, H, scorer, max(1, stride)
        self.sharp: list[float] = []
        self.mean: list[float] = []
        self.std: list[float] = []
        self.diff: list[float] = []
        self.thumb: list = []
        self.faces: dict[int, list] = {}          # frame index -> [(metrics, face sharpness)]
        self._prev = None
        self._rows = _bins(H // 4, 18)
        self._cols = _bins(W // 4, 32)

    def _lap_var(self, g) -> float:
        lap = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
        return float(lap.var())

    def add(self, rgb, n: int):
        np = self.np
        g = rgb[..., 0] * np.float32(0.299) + rgb[..., 1] * np.float32(0.587) + rgb[..., 2] * np.float32(0.114)
        self.sharp.append(self._lap_var(g))
        self.mean.append(float(g.mean()))
        self.std.append(float(g.std()))
        small = g.reshape(self.H // 4, 4, self.W // 4, 4).mean(axis=(1, 3))
        self.diff.append(0.0 if self._prev is None else float(np.abs(small - self._prev).mean()))
        self._prev = small
        r_idx, r_cnt = self._rows
        c_idx, c_cnt = self._cols
        th = np.add.reduceat(np.add.reduceat(small, r_idx, axis=0), c_idx, axis=1) / (r_cnt[:, None] * c_cnt[None, :])
        self.thumb.append(th)
        if self.scorer is not None and n % self.stride == 0 and self.std[-1] >= 10 and 15 <= self.mean[-1] <= 240:
            try:
                found = self.scorer.analyze(rgb)
            except Exception as e:                 # one bad frame must not kill the whole job
                logger.warning("face analysis failed on frame %d: %s", n, e)
                found = []
            items = []
            for m in found:
                x0, y0, x1, y1 = m["bbox"]
                xa, xb = max(0, int(x0 * self.W)), min(self.W, int(x1 * self.W))
                ya, yb = max(0, int(y0 * self.H)), min(self.H, int(y1 * self.H))
                fs = self._lap_var(g[ya:yb, xa:xb]) if (xb - xa > 8 and yb - ya > 8) else 0.0
                items.append((m, fs))
            self.faces[n] = items


def score_frames(F: "_Feat", keyflags: list[bool], half: int = 15) -> dict:
    """Quality score per frame (higher = better) and the reason a frame was thrown out (None = usable)."""
    np = F.np
    S = np.array(F.sharp)
    D = np.array(F.diff)
    n = len(S)
    Dm = D.copy()
    if n > 1:
        Dm[:-1] = np.maximum(D[:-1], D[1:])          # a frame is "unsteady" if it differs a lot from either neighbour
    med_d = float(np.median(D[1:])) if n > 2 else 0.0
    dref = max(1.5, float(np.percentile(D[1:], 75)) if n > 2 else 1.5)
    live = np.array([F.std[i] >= 10 and 15 <= F.mean[i] <= 240 for i in range(n)])      # not blank / black / white
    pool = S[live] if live.any() else S
    s_ref = max(1e-6, float(np.percentile(pool, 90)))
    s_med = max(1e-6, float(np.percentile(pool, 75)))      # typical *sharp* level (a mostly blurry range must not hide its own blur)
    rel = np.zeros(n)
    for i in range(n):
        lo, hi = max(0, i - half), min(n, i + half + 1)
        rel[i] = S[i] / max(1e-6, float(np.percentile(S[lo:hi], 90)))
    rel = np.clip(rel, 0, 1)
    absq = np.clip(S / s_ref, 0, 1)
    stab = 1.0 / (1.0 + Dm / dref)
    key = np.array([1.0 if k else 0.0 for k in keyflags])
    expo = np.array([1.0 - min(1.0, abs(m - 118) / 118) for m in F.mean])
    Q = 0.30 * rel + 0.30 * np.sqrt(absq) + 0.30 * stab + 0.06 * key + 0.04 * expo
    why: list[Optional[str]] = [None] * n
    cut_thr = max(25.0, 6 * med_d + 8)
    for i in range(n):
        if F.std[i] < 10:
            why[i] = "blank/flat"
        elif F.mean[i] < 15 or F.mean[i] > 240:
            why[i] = "too dark/bright"
        elif Dm[i] > cut_thr or D[i] > cut_thr:
            why[i] = "scene change / transition"
        elif S[i] < 0.12 * s_med:
            why[i] = "blurry (far below the typical sharpness)"
        if why[i]:
            Q[i] = -1.0
    return {"Q": Q, "why": why, "rel": rel, "stab": stab, "S": S, "Dm": Dm}


def choose_frames(times: list[float], sc: dict, thumbs: list, min_n: int, max_n: int, duration: float) -> tuple[list[int], list[str]]:
    """Greedy pick of the best frames that differ in TIME and in PICTURE from each other."""
    np = _np()
    Q = sc["Q"]
    notes: list[str] = []
    order = [i for i in np.argsort(-Q) if Q[i] > 0]
    if not order:
        return [], ["no usable frame was found in this range (everything is blank, dark or a transition)"]
    best = float(Q[order[0]])
    qcut = 0.82 * best
    gap0 = min(20.0, max(1.5, duration / max(1, max_n) / 1.2))
    thr0 = 10.0

    def run(gap_f: float, thr_f: float, any_quality: bool) -> list[int]:
        picked: list[int] = []
        for i in order:
            if len(picked) >= (min_n if any_quality else max_n):      # relaxed rounds only fill up to the minimum
                break
            if not any_quality and len(picked) >= min_n and Q[i] < qcut:
                break
            ok = True
            for j in picked:
                if abs(times[i] - times[j]) < gap0 * gap_f or float(np.abs(thumbs[i] - thumbs[j]).mean()) < thr0 * thr_f:
                    ok = False
                    break
            if ok:
                picked.append(int(i))
        return picked

    picked = run(1.0, 1.0, False)
    for gf, tf in ((1.0, 1.0), (0.6, 0.6), (0.35, 0.35), (0.15, 0.1), (0.05, 0.02)):
        if len(picked) >= min_n:
            break
        picked = run(gf, tf, True)
        if len(picked) < min_n:
            notes.append(f"only {len(picked)} different frames at spacing x{gf} / difference x{tf}; relaxing")
    if len(picked) < min_n:
        notes.append(f"WARNING: could only find {len(picked)} usable, different frames (you asked for at least {min_n})")
    return sorted(picked, key=lambda i: times[i]), notes


# ------------------------------------------------------------------- face rating over time
def rate_faces(F: "_Feat", n: int, half: int, prefer_faces: bool) -> dict:
    """Per-frame face composite (None where no usable face) from the raw per-face measurements."""
    np = F.np
    big_sharp = np.full(n, np.nan)
    for i, items in F.faces.items():
        if items and i < n:
            big = max(items, key=lambda it: it[0]["area"])
            big_sharp[i] = big[1]
    comps: list[Optional[dict]] = [None] * n
    for i, items in F.faces.items():
        if not items or i >= n:
            continue
        lo, hi = max(0, i - half), min(n, i + half + 1)
        window = big_sharp[lo:hi]
        ref = float(np.nanmax(window)) if np.isfinite(window).any() else 0.0
        rels = [(fs / ref if ref > 0 else 1.0) for _, fs in items]
        comp = face_scorer.compose([m for m, _ in items], rels)
        if comp and comp["area"] >= 0.006:
            comp["face_sharp_rel"] = float(rels[max(range(len(items)), key=lambda k: items[k][0]["area"])])
            comps[i] = comp
    return {"comps": comps, "analyzed": sorted(F.faces), "with_face": sum(1 for c in comps if c)}


def total_scores(sc: dict, rate: Optional[dict], n: int, stride: int, use_faces: bool, prefer_faces: bool) -> tuple[list[float], list]:
    """Final score of every candidate frame (-1 = not a candidate)."""
    Q = sc["Q"]
    total = [-1.0] * n
    face_of: list = [None] * n
    any_face = bool(rate and rate["with_face"])
    for i in range(n):
        if Q[i] <= 0:
            continue
        if use_faces and rate is not None and i % stride != 0:
            continue                                  # only frames that were face-checked can be chosen
        comp = rate["comps"][i] if (rate is not None and use_faces) else None
        face_of[i] = comp
        if comp is not None:
            total[i] = 0.40 * float(Q[i]) + 0.60 * comp["score"]
        elif prefer_faces and any_face:
            total[i] = 0.82 * float(Q[i])
        else:
            total[i] = float(Q[i])
    return total, face_of


# --------------------------------------------------------------------- final pictures
def _crop_filter(crop: Optional[tuple]) -> str:
    if not crop:
        return ""
    x, y, w, h = [int(v) for v in crop]
    return f",format=rgb24,crop={w}:{h}:{x}:{y}"       # RGB first: yuv420 would round the box to even pixels


def _extract_one(job: ShotJob, track: str, pts: float, fstart: float, fps: float, out_png: Path, crop: Optional[tuple]) -> None:
    half = 0.45 / max(1.0, fps)
    ss = max(0.0, pts - fstart - 2.0)
    vf = f"select='between(t,{pts - half:.5f},{pts + half:.5f})'" + _crop_filter(crop)
    cmd = [job.ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error", "-copyts", "-ss", f"{ss:.3f}", "-i", track,
           "-vf", vf, "-frames:v", "1", "-fps_mode", "passthrough", "-compression_level", "6", str(out_png)]
    logger.debug("ffmpeg (final frame): %s", " ".join(cmd))
    r = run_capture(cmd, timeout=180)
    if r.returncode != 0 or not out_png.exists() or out_png.stat().st_size < 100:
        raise RecordError(f"could not save the frame at {pts:.3f}s: {(r.stderr or '').strip()[-300:]}", kind="ffmpeg")


def _extract_all(job: ShotJob, track: str, pts_list: list[float], fstart: float, fps: float, tmp_dir: Path,
                 crop: Optional[tuple], status: Callable[[str], None]) -> list[Path]:
    """All chosen frames in ONE pass (sorted by time). Falls back to one run per frame if the count does not match."""
    half = 0.45 / max(1.0, fps)
    expr = "+".join(f"between(t,{p - half:.5f},{p + half:.5f})" for p in pts_list)
    ss = max(0.0, min(pts_list) - fstart - 3.0)
    vf = f"select='{expr}'" + _crop_filter(crop)
    pattern = tmp_dir / "frame_%04d.png"
    cmd = [job.ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error", "-copyts", "-ss", f"{ss:.3f}", "-i", track,
           "-vf", vf, "-fps_mode", "passthrough", "-compression_level", "6", "-start_number", "1", str(pattern)]
    logger.debug("ffmpeg (final frames, one pass): %s", " ".join(cmd)[:600])
    r = run_capture(cmd, timeout=1800)
    files = sorted(tmp_dir.glob("frame_*.png"))
    if r.returncode == 0 and len(files) == len(pts_list):
        return files
    status(f"note: one-pass extraction gave {len(files)} of {len(pts_list)} frames ({(r.stderr or '').strip()[-120:]}) - saving them one by one")
    for f in files:
        f.unlink(missing_ok=True)
    out = []
    for k, p in enumerate(pts_list, 1):
        f = tmp_dir / f"frame_{k:04d}.png"
        _extract_one(job, track, p, fstart, fps, f, crop)
        out.append(f)
    return out


# --------------------------------------------------------------------- the job
def run_screenshots(job: ShotJob, status: Callable[[str], None], progress: Callable[[float, str], None],
                    cancel: Optional[threading.Event] = None) -> ShotResult:
    cancel = cancel or threading.Event()
    t_all = time.monotonic()
    work: Optional[Path] = None
    warnings: list[str] = []
    scorer = None
    try:
        np = _np()
        if job.end_sec - job.start_sec < 1:
            raise RecordError("End time must be at least 1 second after the start time.", kind="input")
        if job.max_count < 1 or job.min_count < 1 or job.min_count > job.max_count:
            raise RecordError(f"Minimum ({job.min_count}) must be between 1 and maximum ({job.max_count}).", kind="input")
        base = Path(job.output_dir)
        if base.name.lower() != "screenshots":              # do not make ...\ScreenShots\screenshots\... inside a folder the user already named so
            base = base / "screenshots"
        label = sanitize_filename(job.name or f"{job.title} {format_timestamp_f(job.start_sec)[:8]} to {format_timestamp_f(job.end_sec)[:8]}",
                                  keep_spaces=True)
        folder = unique_path(base / label)
        folder.mkdir(parents=True, exist_ok=True)
        work = folder / "_work"
        work.mkdir(exist_ok=True)
        status(f"Screenshot job: {format_timestamp_f(job.start_sec)} -> {format_timestamp_f(job.end_sec)}, "
               f"{job.min_count}-{job.max_count} shots, crop={job.crop or 'none (full frame)'}, faces={'on' if job.use_faces else 'off'}")
        status(f"Output folder: {folder}")

        # ---- 1. download the video part (video track only)
        outcome, vplan, _ = direct_engine.run_direct_capture(job, work / "capture", status,
                                                              lambda f, l: progress(0.15 * f, "capturing"), cancel, need_audio=False)
        if not vplan:
            raise RecordError("no video track was downloaded", kind="direct_index")
        track = vplan.path
        pv = clip_builder.probe(job.ffprobe, track)
        vs = clip_builder.video_stream(pv)
        fps = clip_builder.fps_of(vs)
        src_w, src_h = int(vs.get("width") or vplan.width), int(vs.get("height") or vplan.height)
        if job.min_height and src_h < job.min_height * 0.95:
            msg = f"The downloaded picture is only {src_w}x{src_h} - below the {job.min_height}p minimum."
            if job.min_height_strict:
                raise RecordError(msg, kind="quality")
            warnings.append(msg)
        origin = clip_builder.track_origin(vplan, pv)
        fstart, org = origin["fstart"], origin["origin"]
        status(f"Video track: {src_w}x{src_h} @ {fps:.3f} fps, file starts at {fstart:.3f}s ({origin['note']})")

        def ft(m: float) -> float:
            return m - org + fstart

        def mt(f: float) -> float:
            return f - fstart + org
        if job.crop:
            x, y, w, h = [int(v) for v in job.crop]
            if w < 8 or h < 8 or x < 0 or y < 0 or x + w > src_w or y + h > src_h:
                raise RecordError(f"The crop box {job.crop} does not fit the {src_w}x{src_h} picture.", kind="input")

        # ---- face model (optional)
        progress(0.16, "analysing")
        scorer = get_face_scorer(job, status)
        if scorer is None and job.use_faces:
            warnings.append("Face analysis was not available - shots were chosen by sharpness / steadiness only.")

        # ---- 2. one pass over every native frame
        AH = max(4, int(round(AW * src_h / src_w / 4)) * 4)
        fs_, fe_ = ft(job.start_sec), ft(job.end_sec)
        native_n = int((fe_ - fs_) * fps) + 1
        step = max(1.0 / fps, job.duration / max(1, job.max_scan_frames))
        gate = f"*(isnan(prev_selected_t)+gte(t-prev_selected_t,{step - 0.4 / fps:.5f}))" if step > 1.05 / fps else ""
        expect = int(job.duration / step) + 1
        stride = max(1, int(np.ceil(expect / 1500))) if scorer else 1
        status(f"Scanning {expect} frames ({'every native frame' if not gate else f'every {step:.2f} s'}), analysis size {AW}x{AH}"
               f"{', faces checked on every ' + str(stride) + ('st' if stride == 1 else 'th') + ' frame' if scorer else ''} - "
               f"this takes a while on purpose: accuracy first.")
        t_scan = time.monotonic()
        vf = (f"select='between(t,{fs_:.4f},{fe_:.4f}){gate}',showinfo,scale={AW}:{AH}:flags=bicubic,format=rgb24")
        F = _Feat(AW, AH, scorer, stride)
        last_log = [time.monotonic()]

        def prog(f: float):
            progress(0.16 + 0.64 * f, "analysing")
            if time.monotonic() - last_log[0] > 5:
                last_log[0] = time.monotonic()
                el = time.monotonic() - t_scan
                status(f"  scan {100 * f:.0f}%  elapsed {el:.0f}s  ETA {el * (1 - f) / max(f, 1e-3):.0f}s  faces seen on {sum(1 for v in F.faces.values() if v)} frames")
        infos = _decode_rgb(job.ffmpeg, track, vf, [], cancel, F.add, "scan", AW, AH, prog, expect)
        n = len(infos)
        if n < 3:
            raise RecordError(f"Only {n} frames could be read inside {format_timestamp_f(job.start_sec)} - "
                              f"{format_timestamp_f(job.end_sec)}.", kind="coverage")
        times = [t for t, _ in infos]
        eff = (times[-1] - times[0]) / max(1, n - 1)
        half = max(3, int(round(1.5 / max(eff, 1e-3))))
        sc = score_frames(F, [k == "I" for _, k in infos], half)
        rejected: dict[str, int] = {}
        for w_ in sc["why"]:
            if w_:
                rejected[w_] = rejected.get(w_, 0) + 1
        rate = rate_faces(F, n, half, job.prefer_faces) if scorer else None
        status(f"Scan done in {time.monotonic() - t_scan:.0f}s: {n} frames measured; usable {n - sum(rejected.values())}; "
               f"rejected {rejected or 'none'}"
               + (f"; frames with a usable face: {rate['with_face']} of {len(rate['analyzed'])} checked" if rate else ""))

        # ---- 3. choose
        total, face_of = total_scores(sc, rate, n, stride, bool(scorer), job.prefer_faces)
        sc2 = dict(sc)
        sc2["Q"] = np.array(total)
        picked, notes = choose_frames(times, sc2, F.thumb, job.min_count, job.max_count, job.duration)
        for nt in notes:
            status(("WARNING: " if nt.startswith("WARNING") else "note: ") + nt.replace("WARNING: ", ""))
            if nt.startswith("WARNING"):
                warnings.append(nt)
        if not picked:
            raise RecordError("No good screenshot could be found in this range (all frames are blank, dark or transitions).",
                              kind="coverage")
        status(f"Chosen {len(picked)} moments - saving them at full {src_w}x{src_h} size ...")
        progress(0.82, "extracting")

        # ---- 4. save
        pts_list = [times[i] for i in picked]
        tmpd = work / "frames"
        tmpd.mkdir(exist_ok=True)
        files = _extract_all(job, track, pts_list, fstart, fps, tmpd, job.crop, status)
        results: list[dict] = []
        digits = max(2, len(str(len(picked))))
        stem = sanitize_filename(job.name or job.title, keep_spaces=True)
        for k, (i, tmp_png) in enumerate(zip(picked, files), 1):
            media_t = mt(times[i])
            png = folder / f"{stem} - {k:0{digits}d} - {format_timestamp_f(media_t).replace(':', '-')}.png"
            tmp_png.replace(png)
            comp = face_of[i]
            info = {"path": str(png), "time": round(media_t, 3), "score": round(float(total[i]), 4), "base_score": round(float(sc["Q"][i]), 4),
                    "sharpness": round(float(sc["S"][i]), 1), "motion": round(float(sc["Dm"][i]), 2), "key_frame": infos[i][1] == "I"}
            if comp:
                info.update({"faces": comp["faces"], "face_score": round(comp["score"], 3), "eyes_open": round(comp["eyes_open"], 2),
                             "expression": round(comp["expression"], 2), "smile": round(comp["smile"], 2),
                             "frontal": round(comp["frontal"], 2), "face_sharpness_rel": round(comp.get("face_sharp_rel", 0), 2)})
            results.append(info)
            status(f"SHOT {k}/{len(picked)}: {format_timestamp_f(media_t)}  score {info['score']:.3f}  sharpness {info['sharpness']:.0f}  "
                   f"motion {info['motion']:.2f}" + (f"  face {info['face_score']:.2f} (eyes {info['eyes_open']:.2f}, expr {info['expression']:.2f})" if comp else "  (no face)")
                   + f"  -> {png.name}")
        report = {"job": {k: v for k, v in job.__dict__.items() if k not in ("formats_override", "direct_override")},
                  "source": {"width": src_w, "height": src_h, "fps": fps, "itag": outcome.get("video_itag")},
                  "scan": {"frames": n, "step_s": round(eff, 4), "rejected": rejected, "seconds": round(time.monotonic() - t_scan, 1),
                           "faces_checked": len(rate["analyzed"]) if rate else 0, "frames_with_face": rate["with_face"] if rate else 0},
                  "shots": results, "warnings": warnings + outcome.get("warnings", []), "elapsed_s": round(time.monotonic() - t_all, 1)}
        rp = folder / "screenshots_report.json"
        rp.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        progress(1.0, "done")
        status(f"DONE in {time.monotonic() - t_all:.0f}s - {len(results)} screenshots (PNG, {src_w}x{src_h}"
               f"{' cropped ' + str(job.crop[2]) + 'x' + str(job.crop[3]) if job.crop else ''}) -> {folder}")
        return ShotResult(True, str(folder), results, str(rp), None, warnings)
    except Cancelled:
        status("Cancelled.")
        return ShotResult(False, error="Cancelled by user")
    except RecordError as e:
        status(f"FAILED ({e.kind}): {e}")
        return ShotResult(False, error=str(e))
    except Exception as e:
        logger.exception("Unexpected error in run_screenshots")
        status(f"CRASH: {type(e).__name__}: {e}")
        return ShotResult(False, error=f"{type(e).__name__}: {e}")
    finally:
        if scorer is not None:
            scorer.close()
        if work and work.exists() and not job.keep_temp:
            import shutil
            shutil.rmtree(work, ignore_errors=True)
