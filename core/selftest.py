"""
Offline self-test ("is my whole recording chain healthy?") - no YouTube needed.

It generates a 60 s test film (white flash + 1 kHz beep on every whole second),
serves it from a local mock "YouTube-like" player, records a 15 s part of it with
the real browser, the real stream tap, the real encoder choice and the real
verification, then MEASURES the picture/sound offset from the flashes and beeps.
If this passes, a failure on a real video is about YouTube, not about your setup.
"""

from __future__ import annotations

import glob
import http.server
import json
import re
import socketserver
import threading
from pathlib import Path
from typing import Callable

from core.process_utils import run_capture
from core.record_models import RecordJob
from core.record_service import record_clip
from utils.config import APP_ROOT
from utils.logging_setup import get_logger

logger = get_logger()
PAGE_SRC = APP_ROOT / "assets" / "selftest" / "page.html"


class _Quiet(http.server.SimpleHTTPRequestHandler):
    """Static files WITH HTTP Range support (206 + Content-Range) - behaves like YouTube's CDN for the direct engine."""

    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        import os
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            self.send_error(404)
            return None
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        f = open(path, "rb")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            s = int(m.group(1) or 0) if m else 0
            e = min(int(m.group(2)) if (m and m.group(2)) else size - 1, size - 1)
            if s >= size:
                self.send_error(416)
                return None
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {s}-{e}/{size}")
            self.send_header("Content-Length", str(e - s + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", self.guess_type(path))
            self.end_headers()
            f.seek(s)
            self._left = e - s + 1
            return f
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", self.guess_type(path))
        self.end_headers()
        self._left = size
        return f

    def copyfile(self, src, dst):
        left = getattr(self, "_left", None)
        while left:
            buf = src.read(min(65536, left))
            if not buf:
                break
            dst.write(buf)
            left -= len(buf)


def _serve(root: Path):
    handler = lambda *a, **k: _Quiet(*a, directory=str(root), **k)  # noqa: E731
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _ff(ffmpeg: str, args: list[str], what: str, timeout: int = 300, cwd: str | None = None):
    r = run_capture([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], timeout=timeout, cwd=cwd)
    if r.returncode != 0:
        raise RuntimeError(f"{what} failed: {(r.stderr or '').strip()[-500:]}")


def _measure_sync(ffmpeg: str, clip: str) -> dict:
    v = run_capture([ffmpeg, "-v", "error", "-i", clip, "-vf", "signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
                     "-an", "-f", "null", "-"], timeout=300)
    flashes: list[float] = []
    t = None
    for line in (v.stdout or "").splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
        m = re.search(r"YAVG=([\d.]+)", line)
        if m and t is not None and float(m.group(1)) > 200 and (not flashes or t - flashes[-1] > 0.5):
            flashes.append(t)
    a = run_capture([ffmpeg, "-v", "info", "-i", clip, "-af", "silencedetect=n=-30dB:d=0.3", "-vn", "-f", "null", "-"], timeout=300)
    beeps = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", a.stderr or "")]
    if not flashes or not beeps:
        return {"ok": False, "why": f"found {len(flashes)} flashes and {len(beeps)} beeps"}
    diffs = [b - min(flashes, key=lambda x: abs(x - b)) for b in beeps[:12]]
    mean_ms = 1000 * sum(diffs) / len(diffs)
    return {"ok": abs(mean_ms) <= 80 and max(abs(d) for d in diffs) * 1000 <= 120, "mean_ms": round(mean_ms, 1),
            "worst_ms": round(1000 * max(abs(d) for d in diffs), 1), "events": len(diffs),
            "first_flash_s": round(flashes[0], 3)}


def run_selftest(ffmpeg: str, ffprobe: str, browser_path: str, work_root: Path, on_status: Callable[[str], None],
                 on_progress: Callable[[float, str], None], cancel: threading.Event, hw_preference: str = "auto",
                 x264_preset: str = "veryfast") -> dict:
    result: dict = {"ok": False, "steps": []}

    def step(name: str, ok: bool, detail: str = ""):
        result["steps"].append({"step": name, "ok": ok, "detail": detail})
        on_status(f"SELF-TEST {'PASS' if ok else 'FAIL'}: {name} {detail}")

    site = Path(work_root) / "site"
    media = site / "media"
    media.mkdir(parents=True, exist_ok=True)
    srv = None
    try:
        enc = run_capture([ffmpeg, "-hide_banner", "-encoders"], timeout=30).stdout or ""
        mux = run_capture([ffmpeg, "-hide_banner", "-muxers"], timeout=30).stdout or ""
        need = [("libvpx-vp9", enc), ("libopus", enc), ("libx264", enc), (" dash", mux), ("webm_chunk", mux)]
        missing = [n.strip() for n, hay in need if n not in hay]
        step("ffmpeg has the needed codecs/muxers", not missing, f"missing: {missing}" if missing else "")
        if missing:
            return result

        on_status("Generating a 60 s test film with flash+beep markers...")
        _ff(ffmpeg, ["-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=60,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:"
                     "enable='lt(mod(t,1),0.1)'", "-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "1200k",
                     "-g", "60", "-keyint_min", "60", "-pix_fmt", "yuv420p", str(site / "v_src.mkv")], "test video")
        _ff(ffmpeg, ["-f", "lavfi", "-i", "aevalsrc='if(lt(mod(t,1),0.1),0.8*sin(2*PI*1000*t),0)':s=48000:d=60",
                     "-c:a", "libopus", "-b:a", "128k", str(site / "a_src.webm")], "test audio")
        # NOTE: ffmpeg's DASH muxer writes init/segment files relative to the WORKING DIRECTORY on some builds
        # (ffmpeg 8.1.2 dumped vinit.mp4 + vseg_*.m4s into the project folder). Run it INSIDE media\\ with relative names.
        _ff(ffmpeg, ["-i", str(site / "v_src.mkv"), "-c", "copy", "-f", "dash", "-dash_segment_type", "mp4", "-seg_duration", "4",
                     "-use_template", "1", "-use_timeline", "0", "-init_seg_name", "vinit.mp4", "-media_seg_name",
                     "vseg_$Number$.m4s", "-single_file", "0", "v.mpd"], "segmenting video", cwd=str(media))
        _ff(ffmpeg, ["-i", str(site / "a_src.webm"), "-map", "0:a", "-c:a", "copy", "-f", "webm_chunk", "-header",
                     "ainit.webm", "-audio_chunk_duration", "4000", "-chunk_start_index", "1", "aseg_%d.chk"],
            "segmenting audio", cwd=str(media))
        # single-file DASH streams with a segment index, like YouTube's itag 137 / 251, for the direct engine
        _ff(ffmpeg, ["-i", str(site / "v_src.mkv"), "-c", "copy", "-f", "mp4", "-movflags",
                     "+frag_keyframe+empty_moov+default_base_moof+global_sidx", "-frag_duration", "4000000",
                     str(media / "vdirect.mp4")], "single-file video with sidx")
        _ff(ffmpeg, ["-i", str(site / "a_src.webm"), "-c", "copy", "-f", "webm", "-dash", "1", "-reserve_index_space",
                     "16000", "-cluster_time_limit", "4000", str(media / "adirect.webm")], "single-file audio with cues")

        def nums(prefix, ext):
            fs = glob.glob(str(media / f"{prefix}*.{ext}"))
            return sorted(fs, key=lambda f: int(re.search(r"_(\d+)\.", f).group(1)))

        def rel(p):
            return "media/" + Path(p).name
        vs, as_ = nums("vseg_", "m4s"), nums("aseg_", "chk")
        man = {"duration": 60.0,
               "video": {"mime": 'video/mp4; codecs="vp09.00.10.08"', "init": "media/vinit.mp4",
                         "segs": [{"url": rel(f), "start": i * 4.0, "dur": 4.0} for i, f in enumerate(vs)]},
               "audio": {"mime": 'audio/webm; codecs="opus"', "init": "media/ainit.webm",
                         "segs": [{"url": rel(f), "start": i * 4.0, "dur": 4.0} for i, f in enumerate(as_)]}}
        (site / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
        (site / "page.html").write_text(PAGE_SRC.read_text(encoding="utf-8"), encoding="utf-8")
        step("test film generated and segmented", len(vs) > 5 and len(as_) > 5, f"{len(vs)} video / {len(as_)} audio segments")

        srv = _serve(site)
        port = srv.server_address[1]
        on_status(f"Mock player served on http://127.0.0.1:{port}/page.html")
        job = RecordJob(url="selftest", start_sec=20.0, end_sec=35.0, output_dir=str(Path(work_root) / "out"), title="Selftest",
                        quality_height=360, codec_mode="any", engine="tap", cut_mode="exact", capture_speed=2.0,
                        page_url_override=f"http://127.0.0.1:{port}/page.html?t=8", browser_path=browser_path,
                        pad_before=12, pad_after=6, ffmpeg=ffmpeg, ffprobe=ffprobe, hw_preference=hw_preference,
                        x264_preset=x264_preset, verify_decode=True)
        res = record_clip(job, on_status, on_progress, cancel)
        step("record 15 s through the real pipeline", res.success, res.error or f"{res.output_path}")
        if not res.success:
            return result
        step("verification checks", True, "; ".join(f"{c['check']}={'ok' if c['ok'] else 'FAIL'}" for c in res.report["validation"]["checks"]))
        sync = _measure_sync(ffmpeg, res.output_path)
        step("picture/sound sync measured from flash+beep", sync.get("ok", False), json.dumps(sync))
        start_ok = abs(sync.get("first_flash_s", 9)) <= 0.12
        step("start time exact (first flash at clip start)", start_ok, f"first flash at {sync.get('first_flash_s')} s")
        # ---- direct (browserless) engine against the same film served WITH Range support
        on_status("Now testing the DIRECT engine (no browser) ...")
        base = f"http://127.0.0.1:{port}/media/"
        vfmt = {"url": base + "vdirect.mp4", "ext": "mp4", "protocol": "https", "vcodec": "vp09.00.10.08", "acodec": "none",
                "height": 360, "width": 640, "fps": 30, "tbr": 1200, "format_id": "selftest-v"}
        afmt = {"url": base + "adirect.webm", "ext": "webm", "protocol": "https", "vcodec": "none", "acodec": "opus", "abr": 128,
                "format_id": "selftest-a"}
        job2 = RecordJob(url="selftest", start_sec=20.0, end_sec=35.0, output_dir=str(Path(work_root) / "out_direct"),
                         title="Selftest direct", quality_height=360, codec_mode="any", engine="direct", cut_mode="exact",
                         ffmpeg=ffmpeg, ffprobe=ffprobe, hw_preference=hw_preference, x264_preset=x264_preset, verify_decode=True,
                         direct_override={"video": vfmt, "audio": afmt})
        res2 = record_clip(job2, on_status, on_progress, cancel)
        step("DIRECT engine: record 15 s without any browser", res2.success, res2.error or f"{res2.output_path}")
        if res2.success:
            sync2 = _measure_sync(ffmpeg, res2.output_path)
            step("DIRECT engine: picture/sound sync", sync2.get("ok", False), json.dumps(sync2))
            step("DIRECT engine: start time exact", abs(sync2.get("first_flash_s", 9)) <= 0.12, f"first flash at {sync2.get('first_flash_s')} s")
        result["ok"] = all(s["ok"] for s in result["steps"])
        result["output"] = res.output_path
        return result
    except Exception as e:
        logger.exception("self-test crashed")
        step("self-test ran without crashing", False, f"{type(e).__name__}: {e}")
        return result
    finally:
        if srv is not None:
            srv.shutdown()
