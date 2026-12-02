"""
Optional web page (Flask + waitress) so the same recorder can be driven from a
phone/tablet on the same Wi-Fi while the PC does the work. Protected by a PIN
that is shown on the PC (window header + log), because the page can start
recordings on your computer.
"""

from __future__ import annotations

import collections
import logging
import secrets
import socket
import threading
import time
from pathlib import Path
from typing import Optional
from flask import Flask, Response, jsonify, request, send_file, send_from_directory

from core import ytdlp_manager
from core.frame_peek import FramePeeker
from core.record_models import RecordJob, ShotJob, extract_video_id
from core.record_service import record_clip
from core.screenshot_engine import run_screenshots
from utils.config import APP_ROOT, load_settings
from utils.logging_setup import get_logger
from utils.timestamps import format_timestamp, format_timestamp_f, parse_timestamp_f

logger = get_logger()
TEMPLATES = APP_ROOT / "templates"


class _RingHandler(logging.Handler):
    def __init__(self, size=600):
        super().__init__()
        self.lines = collections.deque(maxlen=size)
        self.counter = 0
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)-7s] %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.counter += 1
            self.lines.append((self.counter, self.format(record)))
        except Exception:
            pass


def lan_addresses() -> list[str]:
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    return ips


class WebController:
    def __init__(self, get_tools):
        self.get_tools = get_tools
        self.lock = threading.Lock()
        self.check = {"busy": False, "info": "", "qualities": [], "error": None, "duration": 0, "title": "", "vid": ""}
        self.formats: list = []            # stream list from the last successful check (kept out of the JSON state)
        self.on_quit = None                # set by main.py: closes the whole program
        self.job = {"busy": False, "phase": "idle", "progress": 0.0, "messages": [], "result": None, "kind": "record"}
        self.cancel = threading.Event()
        self.shot_files: list[str] = []         # files of the last screenshot job (served by index, never by path)
        self.peeker: Optional[FramePeeker] = None
        self.peek_lock = threading.Lock()
        self.preview = {"busy": False, "ready": False, "error": None, "width": 0, "height": 0, "fps": 0, "duration": 0, "vid": ""}
        self.ring = _RingHandler()
        logging.getLogger("yt_recorder").addHandler(self.ring)

    def do_check(self, url: str):
        with self.lock:
            if self.check["busy"]:
                return
            self.check.update(busy=True, error=None, info="Reading video details...")
        tools = self.get_tools()

        def work():
            try:
                meta = ytdlp_manager.fetch_metadata(tools["yt_dlp"], url)
                opts = ytdlp_manager.quality_options(meta)
                with self.lock:
                    self.formats = meta.formats
                    self.check.update(busy=False, title=meta.title, duration=meta.duration_seconds, vid=extract_video_id(url),
                                      qualities=[{"label": o.label, "height": o.height} for o in opts],
                                      info=f"{meta.title}  |  {format_timestamp(meta.duration_seconds)}")
            except Exception as e:
                with self.lock:
                    self.check.update(busy=False, error=str(e)[-500:], qualities=[
                        {"label": "Best available", "height": 0}, {"label": "2160p", "height": 2160},
                        {"label": "1440p", "height": 1440}, {"label": "1080p", "height": 1080}, {"label": "720p", "height": 720}])
        threading.Thread(target=work, daemon=True).start()

    def do_start(self, p: dict) -> tuple[bool, str]:
        with self.lock:
            if self.job["busy"]:
                return False, "A recording is already running."
        try:
            extract_video_id(p["url"])
            s, e = parse_timestamp_f(p["start"]), parse_timestamp_f(p["end"])
            vid = extract_video_id(p["url"])
        except Exception as ex:
            return False, str(ex)
        if e - s < 1:
            return False, "End must be after start."
        settings = load_settings()
        rs, tools = settings["record"], self.get_tools()
        job = RecordJob(
            url=p["url"], start_sec=float(s), end_sec=float(e), output_dir=rs.get("output_directory") or settings["recording"]["output_directory"],
            title=(self.check.get("title") if self.check.get("vid") == vid else "") or "video",
            custom_name=str(p.get("name", "")).strip()[:150], dry_run=bool(p.get("dry_run", False)),
            min_height=int(rs.get("min_height", 1080)), min_height_strict=bool(rs.get("min_height_strict", True)),
            formats_override=(self.formats if self.check.get("vid") == vid and self.formats else None), quality_height=int(p.get("quality_height", 0)),
            codec_mode=p.get("codec", "auto"), engine=p.get("engine", "auto"), output_format=p.get("format", "MKV"),
            cut_mode=p.get("cut", "exact"), pad_before=float(rs.get("pad_before", 12)), pad_after=float(rs.get("pad_after", 6)),
            capture_speed=float(p.get("speed", 1.0)), verify_decode=bool(p.get("verify", True)), ffmpeg=tools["ffmpeg"],
            ffprobe=tools["ffprobe"], browser_path=rs.get("browser_path", ""), x264_preset=rs.get("x264_preset", "medium"),
            hw_preference=settings["advanced"].get("hardware_acceleration", "auto"), yt_dlp=tools.get("yt_dlp", ""),
            window_mode=rs.get("window_mode", "hidden"))
        self.cancel = threading.Event()
        with self.lock:
            self.job.update(busy=True, phase="starting", progress=0.0, messages=[], result=None, kind="record")

        def status(m):
            with self.lock:
                self.job["messages"].append(time.strftime("%H:%M:%S ") + m)
                del self.job["messages"][:-300]
                self.job["phase"] = m[:140]

        def progress(f, label):
            with self.lock:
                self.job["progress"] = max(self.job["progress"], 0.0) if label == "capture done" else f

        def work():
            res = record_clip(job, status, progress, self.cancel)
            with self.lock:
                self.job.update(busy=False, progress=1.0 if res.success else self.job["progress"],
                                result={"ok": res.success, "output": res.output_path, "error": res.error, "engine": res.engine_used,
                        "lines": (res.report or {}).get("lines") if res.success and (res.report or {}).get("simulation") else None})
        threading.Thread(target=work, daemon=True).start()
        return True, "started"

    # ------------------------------------------------------------- screenshots
    def do_shots(self, p: dict) -> tuple[bool, str]:
        with self.lock:
            if self.job["busy"]:
                return False, "Another job is already running."
        try:
            vid = extract_video_id(p["url"])
            s, e = parse_timestamp_f(p["start"]), parse_timestamp_f(p["end"])
            mn, mx = int(p.get("min_count", 3)), int(p.get("max_count", 12))
        except Exception as ex:
            return False, str(ex)
        if e - s < 1:
            return False, "End must be at least 1 second after start."
        if mn < 1 or mx < mn:
            return False, "Minimum must be 1 or more and not bigger than the maximum."
        crop = p.get("crop")
        if crop:
            try:
                crop = tuple(int(v) for v in crop)
                if len(crop) != 4:
                    raise ValueError
            except Exception:
                return False, "The crop box is not valid."
        settings = load_settings()
        rs, sh, tools = settings["record"], settings.get("shots", {}), self.get_tools()
        out_dir = sh.get("output_directory") or rs.get("output_directory") or settings["recording"]["output_directory"]
        same = self.check.get("vid") == vid
        job = ShotJob(url=p["url"], start_sec=float(s), end_sec=float(e), output_dir=out_dir, name=str(p.get("name", "")).strip()[:150],
                      title=(self.check.get("title") if same else "") or "video", quality_height=int(p.get("quality_height", 0)),
                      codec_mode="quality", min_count=mn, max_count=mx, crop=crop, ffmpeg=tools["ffmpeg"], ffprobe=tools["ffprobe"],
                      yt_dlp=tools.get("yt_dlp", ""), formats_override=(self.formats if same and self.formats else None),
                      min_height=int(rs.get("min_height", 1080)), min_height_strict=bool(rs.get("min_height_strict", True)),
                      use_faces=bool(p.get("use_faces", True)), prefer_faces=bool(p.get("prefer_faces", True)),
                      models_dir=str(APP_ROOT / "models"))
        self.cancel = threading.Event()
        with self.lock:
            self.job.update(busy=True, phase="starting", progress=0.0, messages=[], result=None, kind="shots")
        logger.info("=== SCREENSHOT job (web): %s", {k: (v if k != "formats_override" else (f"<{len(v)} formats>" if v else None))
                                                      for k, v in job.__dict__.items()})

        def status(m):
            with self.lock:
                self.job["messages"].append(time.strftime("%H:%M:%S ") + m)
                del self.job["messages"][:-300]
                self.job["phase"] = m[:140]

        def progress(f, label):
            with self.lock:
                self.job["progress"] = max(0.0, min(1.0, f))

        def work():
            res = run_screenshots(job, status, progress, self.cancel)
            with self.lock:
                self.shot_files = [f["path"] for f in res.files] if res.success else []
                shots = [{k: v for k, v in f.items() if k != "path"} | {"name": Path(f["path"]).name} for f in res.files]
                self.job.update(busy=False, progress=1.0 if res.success else self.job["progress"],
                                result={"ok": res.success, "output": res.folder, "error": res.error, "shots": shots,
                                        "warnings": res.warnings})
        threading.Thread(target=work, daemon=True).start()
        return True, "started"

    # --------------------------------------------------------------- preview
    def do_preview_load(self, p: dict) -> tuple[bool, str]:
        vid = None
        try:
            vid = extract_video_id(p["url"])
        except Exception as ex:
            return False, str(ex)
        if self.check.get("vid") != vid or not self.formats:
            return False, "Press 'Check video' first (it reads the stream list the preview needs)."
        with self.lock:
            if self.preview["busy"]:
                return True, "already loading"
            self.preview.update(busy=True, ready=False, error=None, vid=vid)
        tools = self.get_tools()
        rs = load_settings()["record"]
        height = int(p.get("quality_height", 0))

        def work():
            try:
                pk = FramePeeker(tools["ffmpeg"], self.formats, height, "quality", APP_ROOT / "temp" / "peek_web", lambda m: logger.info(m),
                                 min_height=int(rs.get("min_height", 1080)), min_strict=bool(rs.get("min_height_strict", True)))
                pk.open()
                with self.peek_lock:
                    self.peeker = pk
                with self.lock:
                    self.preview.update(busy=False, ready=True, width=pk.width, height=pk.height, fps=pk.fps,
                                        duration=float(self.check.get("duration") or pk.duration))
            except Exception as e:
                logger.exception("web preview failed")
                with self.lock:
                    self.preview.update(busy=False, ready=False, error=str(e)[-300:])
        threading.Thread(target=work, daemon=True).start()
        return True, "loading"

    def preview_frame(self, t: float, step: int, cur: float) -> tuple[Path, float]:
        with self.peek_lock:
            pk = self.peeker
            if pk is None:
                raise RuntimeError("preview not loaded")
            out = APP_ROOT / "temp" / "peek_web" / f"web_view_{int(time.time() * 1000) % 5}.png"
            if step:
                return pk.step(cur, step, out, 960)
            return pk.frame(t, out, 960)


def create_app(controller: WebController, pin: str) -> Flask:
    app = Flask(__name__)
    # ip -> {wrong PIN value: time}. v2.3.1: only DISTINCT wrong values count. An old browser tab that keeps sending the same stale PIN
    # every 2 s is ONE wrong value (it used to fill the counter, block the IP and lock out the right PIN as well).
    fails: dict[str, dict[str, float]] = {}
    logged: dict[tuple, float] = {}
    blocked_logged: dict[str, float] = {}
    unlocked_logged: dict[str, float] = {}
    LIMIT, WINDOW = 5, 60

    def authed() -> bool:
        ip = request.remote_addr or "?"
        now = time.time()
        given = request.headers.get("X-PIN", request.args.get("pin", ""))
        if not given:                                    # page not unlocked yet: not an attack, not worth a log line
            return False
        bad = {v: t for v, t in fails.get(ip, {}).items() if now - t < WINDOW}
        fails[ip] = bad
        if given in bad:                                 # same wrong PIN again (stale tab): refuse quietly, it counts only once
            if now - logged.get((ip, given), 0) > 600:
                logged[(ip, given)] = now
                logger.warning("WEB: %s keeps sending an old / wrong PIN (an old browser tab? close it or press Ctrl+F5 on that page)", ip)
            return False
        if len(bad) >= LIMIT:                            # many DIFFERENT wrong PINs = guessing: refuse everything new for a minute
            if now - blocked_logged.get(ip, 0) > WINDOW:
                blocked_logged[ip] = now
                logger.warning("WEB: %d different wrong PINs from %s within a minute - new tries are refused for a minute", LIMIT, ip)
            return False
        if secrets.compare_digest(given, pin):
            fails[ip] = {}
            if now - unlocked_logged.get(ip, 0) > 300:   # one line, so the log says clearly that the right PIN was accepted
                unlocked_logged[ip] = now
                logger.info("WEB: correct PIN - unlocked from %s", ip)
            return True
        bad[given] = now
        # a stale browser tab keeps sending the same old PIN; unlocking with the right PIN must not make it "new" again,
        # so this is remembered separately from the lock-out counter (it was the cause of the line-every-2-seconds flood)
        if now - logged.get((ip, given), 0) > 600:
            logged[(ip, given)] = now
            logger.warning("WEB: wrong PIN from %s (%d of %d different wrong PINs allowed per minute) - the same wrong PIN will not be logged again for 10 minutes",
                           ip, len(bad), LIMIT)
        return False

    @app.post("/api/auth")
    def api_auth():
        return (jsonify(ok=True, message="Correct PIN - unlocked"), 200) if authed() else (jsonify(ok=False, error="bad pin"), 403)

    @app.post("/api/shots")
    def api_shots():
        if not authed():
            return jsonify(error="bad pin"), 403
        ok, msg = controller.do_shots(request.get_json(silent=True) or {})
        return jsonify(ok=ok, message=msg), (200 if ok else 400)

    @app.post("/api/preview/load")
    def api_preview_load():
        if not authed():
            return jsonify(error="bad pin"), 403
        ok, msg = controller.do_preview_load(request.get_json(silent=True) or {})
        return jsonify(ok=ok, message=msg), (200 if ok else 400)

    @app.get("/api/preview/frame")
    def api_preview_frame():
        if not authed():
            return jsonify(error="bad pin"), 403
        try:
            png, t = controller.preview_frame(float(request.args.get("t", 0)), int(request.args.get("step", 0)),
                                               float(request.args.get("cur", 0)))
        except Exception as e:
            return jsonify(error=str(e)[-300:]), 500
        resp = send_file(png, mimetype="image/png", max_age=0)
        resp.headers["X-Frame-Time"] = f"{t:.4f}"
        resp.headers["Access-Control-Expose-Headers"] = "X-Frame-Time"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/shotfile/<int:idx>")
    def api_shotfile(idx: int):
        if not authed():
            return jsonify(error="bad pin"), 403
        files = controller.shot_files
        if idx < 0 or idx >= len(files) or not Path(files[idx]).exists():
            return jsonify(error="no such file"), 404
        return send_file(files[idx], mimetype="image/png", max_age=0)

    @app.get("/logo.png")
    def logo():
        return send_from_directory(APP_ROOT / "assets", "logo_96.png")

    @app.post("/api/quit")
    def api_quit():
        if not authed():
            return jsonify(error="bad pin"), 403
        logger.warning("WEB: 'Quit app on PC' pressed on %s", request.remote_addr)
        if controller.on_quit:
            controller.on_quit()
        return jsonify(ok=True, message="The program on the PC is closing.")

    @app.get("/")
    def index():
        resp = send_from_directory(TEMPLATES, "index.html")
        resp.headers["Cache-Control"] = "no-store"      # never show an old copy of the page after an update
        return resp

    @app.post("/api/check")
    def api_check():
        if not authed():
            return jsonify(error="bad pin"), 403
        controller.do_check((request.get_json(silent=True) or {}).get("url", ""))
        return jsonify(ok=True)

    @app.get("/api/state")
    def api_state():
        if not authed():
            return jsonify(error="bad pin"), 403
        since = int(request.args.get("since", 0))
        with controller.lock:
            return jsonify(check=controller.check, job=controller.job, preview=controller.preview,
                           log=[{"id": i, "t": t} for i, t in controller.ring.lines if i > since][-200:])

    @app.post("/api/start")
    def api_start():
        if not authed():
            return jsonify(error="bad pin"), 403
        ok, msg = controller.do_start(request.get_json(silent=True) or {})
        return jsonify(ok=ok, message=msg), (200 if ok else 400)

    @app.post("/api/stop")
    def api_stop():
        if not authed():
            return jsonify(error="bad pin"), 403
        controller.cancel.set()
        return jsonify(ok=True)

    return app


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def pick_port(preferred: int) -> int:
    """First free port at or after `preferred` (the configured one may be taken by another program)."""
    for p in range(preferred, preferred + 30):
        if _port_free(p):
            if p != preferred:
                logger.warning("Port %d is already in use by another program -> using %d instead "
                               "(change the port in SETTINGS).", preferred, p)
            return p
    raise OSError(f"No free port found between {preferred} and {preferred + 29}")


def start_web(controller: WebController, port: int) -> dict:
    """Start waitress on all interfaces in a background thread. Returns connection info."""
    from waitress import serve
    requested = port
    port = pick_port(port)
    pin = f"{secrets.randbelow(900000) + 100000}"
    app = create_app(controller, pin)

    def run():
        try:
            serve(app, host="0.0.0.0", port=port, threads=6, _quiet=True)
        except Exception:
            logger.exception("The Wi-Fi web server stopped")
    threading.Thread(target=run, name="waitress", daemon=True).start()
    urls = [f"http://{ip}:{port}" for ip in lan_addresses()] or [f"http://localhost:{port}"]
    logger.info("WEB UI running. Open one of %s on any device on the same Wi-Fi. PIN: %s", urls, pin)
    logger.info("Windows may ask to allow the app through the firewall - allow it for PRIVATE networks only.")
    return {"urls": urls, "pin": pin, "port": port, "requested_port": requested}
