"""
Browser-driven recording engines.

Both engines play the YouTube video in a real Brave/Chrome/Edge window (own
profile, attached through CDP) at the quality you chose:

  * TAP engine (default, best): copies the ORIGINAL encoded segments the player
    feeds to the decoder (MSE). No re-encoding, perfect A/V timeline, no screen
    needed. See assets/js/mse_tap.js.
  * COMPAT engine (fallback): records the <video> element itself with
    captureStream()+MediaRecorder. Re-encodes inside the browser, so it is used
    only if the tap captures nothing (e.g. YouTube changes how it feeds MSE).
"""

from __future__ import annotations

import json
import threading
import time
from typing import Callable, Optional

from core.browser_session import BrowserError, BrowserOptions, BrowserSession, browser_label, find_browser
from core.capture_store import CaptureStore
from core.cdp_client import CdpError
from core.record_models import Cancelled, RecordError, RecordJob, extract_video_id, watch_url
from utils.config import APP_ROOT
from utils.logging_setup import get_logger

logger = get_logger()

ASSET_DIR = APP_ROOT / "assets" / "js"

HEIGHT_OF = {"tiny": 144, "small": 240, "medium": 360, "large": 480, "hd720": 720, "hd1080": 1080,
             "hd1440": 1440, "hd2160": 2160, "hd2880": 2880, "highres": 4320}


def read_asset(name: str) -> str:
    return (ASSET_DIR / name).read_text(encoding="utf-8")


def block_list_for(mode: str, height: int) -> list[str]:
    if mode == "auto":
        mode = "h264" if 0 < height <= 1080 else "vp9"
    if mode == "h264":
        return ["vp9", "vp09", "av01", "av1"]
    if mode == "vp9":
        return ["av01", "av1"]
    return []


def choose_level(levels: list[str], want_height: int) -> tuple[Optional[str], list[str]]:
    """Pick the player quality level for the wanted height. Returns (level, warnings)."""
    avail = [(HEIGHT_OF[l], l) for l in levels if l in HEIGHT_OF]
    if not avail:
        return None, ["player reported no quality levels"]
    avail.sort()
    warnings: list[str] = []
    if want_height <= 0:
        return avail[-1][1], warnings
    for h, l in avail:
        if h == want_height:
            return l, warnings
    higher = [a for a in avail if a[0] > want_height]
    if higher:
        warnings.append(f"{want_height}p not offered; using next higher {higher[0][0]}p")
        return higher[0][1], warnings
    warnings.append(f"{want_height}p not offered; best available is {avail[-1][0]}p (QUALITY DOWNGRADE)")
    return avail[-1][1], warnings


class BrowserRun:
    """Shared plumbing: launch browser, install scripts, load page, settle quality."""

    def __init__(self, job: RecordJob, store: CaptureStore, status: Callable[[str], None],
                 progress: Callable[[float, str], None], cancel: threading.Event):
        self.job = job
        self.store = store
        self.status = status
        self.progress = progress
        self.cancel = cancel
        self.session: Optional[BrowserSession] = None
        self.cdp = None
        self.browser_name = ""
        self.level: Optional[str] = None
        self.want_height = job.quality_height
        self.warnings: list[str] = []
        self.pad_start = max(0.0, job.start_sec - job.pad_before)
        self.pad_end = job.end_sec + job.pad_after

    # ------------------------------------------------------------ utilities
    def check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled()

    def js(self, expr: str, timeout: float = 30.0, await_promise: bool = False):
        assert self.cdp is not None
        return self.cdp.evaluate(expr, await_promise=await_promise, timeout=timeout)

    def info(self) -> dict:
        try:
            return self.js("ytr && ytr.info ? ytr.info() : {}") or {}
        except CdpError as e:
            logger.debug("info() failed: %s", e)
            return {}

    # ---------------------------------------------------------------- launch
    def open(self):
        path = find_browser(self.job.browser_path)
        if not path:
            raise RecordError(
                "No Chromium-based browser found. Install/point to Brave, Chrome or Edge in Settings "
                "(field 'Browser executable').", kind="no_browser")
        self.browser_name = browser_label(path)
        shown = {"hidden": "hidden (no window)", "offscreen": "off-screen window", "visible": "visible window"}.get(self.job.window_mode, "")
        self.status(f"Starting {self.browser_name} ({shown}, own recorder profile)...")
        self.session = BrowserSession(BrowserOptions(
            path=path, extra_args=tuple(self.job.browser_extra_args), mute=True, window_mode=self.job.window_mode))
        try:
            self.cdp = self.session.start()
        except BrowserError as e:
            raise RecordError(str(e), kind="browser")
        cfg = {"blockCodecs": block_list_for(self.job.codec_mode, self.want_height)}
        script = ("window.__ytr_cfg = " + json.dumps(cfg) + ";\n" + read_asset("mse_tap.js") + "\n"
                  + read_asset("yt_driver.js") + "\n" + read_asset("rec_capture.js"))
        self.cdp.send("Page.enable")
        self.cdp.send("Runtime.enable")
        ua = self.session.user_agent
        if self.job.window_mode == "hidden" and "Headless" in ua:
            # new headless still announces "HeadlessChrome"; present the normal browser name instead
            self.cdp.send("Emulation.setUserAgentOverride", {"userAgent": ua.replace("HeadlessChrome", "Chrome"),
                                                             "acceptLanguage": "en-US,en"})
            logger.info("Hidden mode: user agent set to %s", ua.replace("HeadlessChrome", "Chrome"))
        self.cdp.send("Runtime.addBinding", {"name": "__ytr_chunk"})
        self.cdp.on("Runtime.bindingCalled", self.store.on_message)
        self.cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": script})
        logger.info("Injected recorder scripts; codec block list = %s", cfg["blockCodecs"])

    def close(self):
        if self.session is not None and not self.job.keep_browser_open:
            self.session.stop()
        elif self.session is not None:
            logger.info("Leaving the browser open (setting 'keep browser open')")
            if self.session.cdp:
                self.session.cdp.close()

    # ------------------------------------------------------------- page prep
    def load_and_prepare(self, seek_to: float):
        job = self.job
        url = job.page_url_override or watch_url(extract_video_id(job.url), seek_to)
        self.status(f"Opening the video page: {url}")
        res = self.cdp.send("Page.navigate", {"url": url}, timeout=60)
        if res.get("errorText"):
            raise RecordError(f"Navigation failed: {res['errorText']}", kind="navigation")

        deadline = time.monotonic() + 120
        info: dict = {}
        last_note = 0.0
        while time.monotonic() < deadline:
            self.check_cancel()
            info = self.info()
            problem = None
            try:
                problem = self.js("ytr.pageProblem && ytr.pageProblem()")
            except CdpError:
                pass
            if problem == "consent":
                self.js("ytr.acceptConsent()")
            elif problem in ("bot_check", "sign_in_required", "unavailable", "members_only"):
                raise RecordError(self._problem_text(problem), kind=problem)
            if info.get("hasPlayer") and info.get("hasVideo") and info.get("levels"):
                break
            if time.monotonic() - last_note > 8:
                self.status("Waiting for the YouTube player to become ready...")
                last_note = time.monotonic()
            time.sleep(0.7)
        else:
            raise RecordError("The YouTube player did not become ready within 120 s.", kind="player_timeout")

        self.status(f"Player ready: '{info.get('title')}' duration={info.get('duration')}s "
                    f"levels={info.get('levels')}")
        self._wait_out_ads()
        self.check_cancel()

        level, warns = choose_level(info.get("levels", []), self.want_height)
        self.warnings += warns
        for w in warns:
            self.status("WARNING: " + w)
        if level is None:
            raise RecordError("YouTube did not offer any selectable quality for this video.", kind="quality")
        self.level = level
        self.status(f"Locking the player to quality '{level}' ({HEIGHT_OF.get(level)}p)...")
        self.js("ytr.pause()")
        self.js(f"ytr.setQuality({json.dumps(level)})")
        self.js(f"ytr.setRate({float(self.job.capture_speed)})")
        self.js("ytr.mute(true)")
        self.js(f"ytr.seek({seek_to})")
        self.js("ytr.play()")
        self._confirm_quality(level)

    def _problem_text(self, kind: str) -> str:
        return {
            "bot_check": "YouTube asked to confirm you are not a bot. Click 'Sign-in browser' once, sign in to YouTube "
                         "(and solve any check), close that window, then record again.",
            "sign_in_required": "This video needs you to be signed in. Use 'Sign-in browser' once, then retry.",
            "unavailable": "YouTube says this video is unavailable/private.",
            "members_only": "This is a members-only video. Sign in with a member account via 'Sign-in browser'.",
        }.get(kind, kind)

    def _wait_out_ads(self):
        waited = 0.0
        while self.info().get("ad"):
            self.check_cancel()
            if waited == 0:
                self.status("An advert is playing - waiting for it to finish (ad data is never recorded)...")
            self.js("ytr.skipAd()")
            time.sleep(1.0)
            waited += 1.0
            if waited > 180:
                raise RecordError("Advert did not finish within 180 s. Sign in with Premium or use an ad blocker "
                                  "(Brave Shields).", kind="ads")

    def _confirm_quality(self, level: str):
        want_h = HEIGHT_OF.get(level, 0)
        t0 = time.monotonic()
        last_set = t0
        while time.monotonic() - t0 < 40:
            self.check_cancel()
            info = self.info()
            vh = int(info.get("vh") or 0)
            if info.get("quality") == level and vh >= want_h * 0.95:
                self.status(f"Quality confirmed: player says '{info.get('quality')}', picture {info.get('vw')}x{vh}")
                return
            if time.monotonic() - last_set > 4:
                self.js(f"ytr.setQuality({json.dumps(level)})")
                last_set = time.monotonic()
            time.sleep(0.8)
        info = self.info()
        msg = (f"Quality not confirmed after 40 s (player '{info.get('quality')}', picture "
               f"{info.get('vw')}x{info.get('vh')}). Continuing - the assembler verifies the real picture size.")
        self.warnings.append(msg)
        self.status("WARNING: " + msg)


# =========================================================================
#  TAP ENGINE
# =========================================================================
def run_tap_capture(job: RecordJob, store: CaptureStore, status, progress, cancel) -> dict:
    run = BrowserRun(job, store, status, progress, cancel)
    t_begin = time.monotonic()
    try:
        run.open()
        run.load_and_prepare(run.pad_start)
        if run.want_height == 0:
            run.want_height = HEIGHT_OF.get(run.level or "", 0)
        min_h = HEIGHT_OF.get(run.level or "", 0)

        status(f"Recording {job.start_sec:.1f}-{job.end_sec:.1f}s "
               f"(with {job.pad_before:.0f}s/{job.pad_after:.0f}s safety padding) at speed {job.capture_speed}x ...")
        budget = (run.pad_end - run.pad_start) / max(0.25, job.capture_speed) * 3 + 300
        last_status = 0.0
        last_chunk_count = store.chunk_count()
        last_progress_at = time.monotonic()
        recoveries = 0
        playing_since = time.monotonic()
        done = False

        while time.monotonic() - t_begin < budget:
            run.check_cancel()
            if run.cdp is None or not run.cdp.alive:
                raise RecordError("The browser connection was lost (window closed?).", kind="browser_lost")
            info = run.info()
            problem = None
            try:
                problem = run.js("ytr.pageProblem()")
            except CdpError:
                pass
            if problem in ("bot_check", "sign_in_required"):
                raise RecordError(run._problem_text(problem), kind=problem)
            if info.get("ad"):
                run.js("ytr.skipAd()")

            vlo, vhi, vcount, vbytes = store.coverage_filtered("video", min_h, run.pad_start + 0.05)
            alo, ahi, acount, abytes = store.coverage_filtered("audio", 0, run.pad_start + 0.05)
            n_chunks = store.chunk_count()
            if n_chunks != last_chunk_count:
                last_chunk_count = n_chunks
                last_progress_at = time.monotonic()

            frac = 0.0
            if vhi is not None and ahi is not None:
                frac = max(0.0, min(1.0, (min(vhi, ahi) - run.pad_start) / max(1.0, run.pad_end - run.pad_start)))
            progress(frac, "capturing")

            if time.monotonic() - last_status > 5:
                last_status = time.monotonic()
                status(f"t={info.get('time') or 0:8.1f}s q={info.get('quality')} {info.get('vw')}x{info.get('vh')} "
                       f"state={info.get('state')} dropped={info.get('dropped')}/{info.get('total')} | "
                       f"video {vcount} chunks {vbytes/1048576:.1f} MB to {vhi if vhi is None else round(vhi,1)}s | "
                       f"audio {acount} chunks {abytes/1048576:.1f} MB to {ahi if ahi is None else round(ahi,1)}s")

            if (vlo is not None and alo is not None and vlo <= job.start_sec + 0.05 and alo <= job.start_sec + 0.05
                    and vhi is not None and ahi is not None and vhi >= run.pad_end - 0.5 and ahi >= run.pad_end - 0.5):
                done = True
                break
            dur = info.get("duration") or 0
            if dur and vhi is not None and ahi is not None and vhi >= dur - 0.5 and ahi >= dur - 0.5 \
                    and vlo is not None and vlo <= job.start_sec + 0.05:
                done = True  # clip runs to the very end of the video
                break

            # nothing captured at all although playback runs -> engine cannot work here
            if n_chunks == 0 and time.monotonic() - playing_since > 45 and info.get("state") in (1, 3):
                st = run.js("ytr.tapStatus ? ytr.tapStatus() : null")
                raise RecordError(
                    "No media segments were captured although the video is playing (YouTube may be feeding the "
                    f"decoder in a way the tap cannot see). tap status: {st}", kind="no_segments", details={"tap": st})

            # stuck? nudge playback
            if time.monotonic() - last_progress_at > 40:
                recoveries += 1
                status(f"No new data for 40 s - nudging playback (attempt {recoveries}/4)...")
                if recoveries > 4:
                    raise RecordError("Capture stalled: no new data after 4 recovery attempts.", kind="stalled")
                run.js(f"ytr.setQuality({json.dumps(run.level)})")
                tcur = info.get("time") or run.pad_start
                run.js(f"ytr.seek({max(run.pad_start, (vhi or tcur) - 1)})")
                run.js("ytr.play()")
                last_progress_at = time.monotonic()
            time.sleep(1.0)
        if not done:
            raise RecordError("Capture timed out before the whole range was received.", kind="timeout")

        final = run.info()
        run.js("ytr.pause()")
        status("Range received - waiting for the last chunks to reach disk...")
        for _ in range(60):
            st = run.js("ytr.tapStatus()") or {}
            if not st.get("pending"):
                break
            time.sleep(0.5)
        time.sleep(0.8)
        st = run.js("ytr.tapStatus()") or {}
        progress(1.0, "capture done")
        return {
            "engine": "tap", "browser": run.browser_name, "level": run.level, "warnings": run.warnings,
            "final_info": final, "tap_status": st, "capture_seconds": round(time.monotonic() - t_begin, 1),
            "pad_start": run.pad_start, "pad_end": run.pad_end,
        }
    finally:
        run.close()



# =========================================================================
#  COMPAT ENGINE
# =========================================================================
REC_MIMES = [
    "video/mp4;codecs=avc1.640028,mp4a.40.2",
    "video/webm;codecs=h264,opus",
    "video/webm;codecs=vp9,opus",
    "video/webm;codecs=vp8,opus",
]


def run_compat_capture(job: RecordJob, store: CaptureStore, status, progress, cancel) -> dict:
    job.capture_speed = 1.0  # wall-clock based timing: must be real time
    run = BrowserRun(job, store, status, progress, cancel)
    t_begin = time.monotonic()
    pre = 3.0
    try:
        run.open()
        run.load_and_prepare(max(0.0, job.start_sec - pre))
        height = HEIGHT_OF.get(run.level or "", 1080)
        vbps = 8_000_000 if height <= 720 else 20_000_000 if height <= 1080 else 40_000_000 if height <= 1440 else 60_000_000
        run.js("ytr.pause()")
        run.js(f"ytr.seek({max(0.0, job.start_sec - pre)})")
        run.js("ytr.play()")
        t0 = time.monotonic()
        while True:
            run.check_cancel()
            info = run.info()
            if info.get("state") == 1 and abs((info.get("time") or 0) - max(0.0, job.start_sec - pre)) < 1.5:
                break
            if time.monotonic() - t0 > 90:
                raise RecordError("Playback did not start at the requested position.", kind="timeout")
            time.sleep(0.4)
        res = run.js("ytr.capStart(%s)" % json.dumps({"mimes": REC_MIMES, "vbps": vbps, "abps": 256000, "slice": 1000}))
        if not res or not res.get("ok"):
            raise RecordError(f"Compatibility recorder could not start: {res}", kind="rec_unsupported")
        status(f"Compat recorder started ({res.get('mime')}, {vbps/1e6:.0f} Mbps) - real-time capture, "
               f"this takes as long as the clip.")
        target_end = job.end_sec + 2.0
        budget = (target_end - job.start_sec + pre) * 3 + 300
        last_status = 0.0
        while time.monotonic() - t_begin < budget:
            run.check_cancel()
            if run.cdp is None or not run.cdp.alive:
                raise RecordError("The browser connection was lost (window closed?).", kind="browser_lost")
            info = run.info()
            t = info.get("time") or 0
            progress(max(0.0, min(1.0, (t - (job.start_sec - pre)) / max(1.0, target_end - (job.start_sec - pre)))), "recording")
            if time.monotonic() - last_status > 5:
                last_status = time.monotonic()
                status(f"t={t:8.1f}s state={info.get('state')} dropped={info.get('dropped')}/{info.get('total')} "
                       f"recorded {store.rec_bytes/1048576:.1f} MB")
            if t >= target_end or info.get("state") == 0:
                break
            time.sleep(1.0)
        else:
            raise RecordError("Compat recording timed out.", kind="timeout")
        run.js("ytr.capStop()", await_promise=True, timeout=60)
        for _ in range(60):
            st = run.js("ytr.capStatus()") or {}
            if not st.get("pending"):
                break
            time.sleep(0.5)
        time.sleep(0.8)
        final = run.info()
        progress(1.0, "capture done")
        return {
            "engine": "capture", "browser": run.browser_name, "level": run.level, "warnings": run.warnings,
            "final_info": final, "rec_meta": store.rec_meta, "map_samples": len(store.map_samples),
            "capture_seconds": round(time.monotonic() - t_begin, 1), "pre_roll": pre,
        }
    finally:
        run.close()
