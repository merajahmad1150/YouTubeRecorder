"""RECORD tab - the main feature: record a time range of a YouTube video at the quality you choose."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from core import selftest, ytdlp_manager
from core.browser_session import open_signin_browser
from core.frame_peek import FramePeeker
from core.record_models import RecordJob, extract_video_id
from core.record_service import record_clip
from ui.preview import PickerWindow
from ui.theme import C, GradientButton, section_title, style_text
from ui.widgets import enable_text_drop, tip
from utils.config import APP_ROOT
from utils.logging_setup import get_logger
from utils.timestamps import TimestampError, format_timestamp, format_timestamp_f, parse_timestamp, parse_timestamp_f

logger = get_logger()

CODECS = {"Auto  (H.264 up to 1080p, VP9 above)": "auto", "H.264 only  (smoothest on this laptop)": "h264",
          "VP9  (needed for 1440p / 4K)": "vp9", "Any  (let YouTube decide)": "any"}
SPEEDS = {"1x  (safest, real time)": 1.0, "1.5x": 1.5, "2x  (faster capture)": 2.0}
ENGINES = {"Auto  (direct first, then hidden browser)": "auto", "Direct only  (no browser, fastest)": "direct",
           "Browser stream-tap only": "tap", "Compatibility recorder only": "capture"}
CUTS = {"Exact cut  (re-encode, hardware if possible)": "exact", "Lossless copy  (starts at previous keyframe)": "copy"}
FALLBACK_LADDER = [("Best available", 0), ("2160p", 2160), ("1440p", 1440), ("1080p", 1080), ("720p", 720)]


def _clean_t(t: float) -> str:
    """00:10:13.480 -> 00:10:13.48, 00:10:13.000 -> 00:10:13"""
    return format_timestamp_f(t).rstrip("0").rstrip(".")


class RecordTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(14, 8))
        self.app = app
        self.metadata = None
        self.metadata_vid = ""
        self.q_map: dict[str, int] = {}
        self.cancel_event = threading.Event()
        self.busy = False
        self._ui_q: "queue.Queue" = queue.Queue()
        self._build()
        self.after(100, self._drain)

    # ------------------------------------------------------------------ UI
    def _lab(self, row, col, icon, text, color):
        section_title(self, icon, text, color).grid(row=row, column=col, sticky="w", pady=3, padx=(0, 8))

    def _build(self):
        """Compact two-column layout so START/STOP stay visible on a 1366x768 laptop screen."""
        rs = self.app.settings.get("record", {})
        g = self
        g.columnconfigure(1, weight=1)
        g.columnconfigure(3, weight=1)

        self._lab(0, 0, "●", "YouTube link", C["red"])
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(g, textvariable=self.url_var)
        self.url_entry.grid(row=0, column=1, columnspan=4, sticky="we", pady=3)
        tip(self.url_entry, "Paste the YouTube link here (or drag a link onto this box). Press F5 or CHECK VIDEO to read the video details.")
        enable_text_drop(self.url_entry, lambda t: self.url_var.set(t), logger)
        self.url_var.trace_add("write", lambda *a: self._url_changed())
        self.check_btn = GradientButton(g, "🔍  CHECK VIDEO  (F5)", self._on_check, colors=("#2563eb", "#06b6d4"), width=200, height=32)
        self.check_btn.grid(row=1, column=1, sticky="w", pady=(2, 4))

        tip(self.check_btn, "Reads the title, length and the REAL list of qualities from YouTube. Nothing is downloaded.")
        self._lab(2, 0, "✎", "Name", C["pink"])
        self.name_var = tk.StringVar()
        self.name_entry = ttk.Entry(g, textvariable=self.name_var)
        self.name_entry.grid(row=2, column=1, columnspan=4, sticky="we", pady=3)
        tip(self.name_entry, "The file name of the recording, e.g.  Bhardo Jholi Meri Ya Muhammad  ->  Bhardo Jholi Meri Ya Muhammad.mkv\n"
                             "Type it in Roman letters (A-Z). Left empty = video title + the clip's time range. An existing file is never overwritten.")

        self.info = tk.Text(g, height=3, state="disabled", wrap="word")
        style_text(self.info)
        self.info.grid(row=3, column=0, columnspan=5, sticky="we", pady=3)
        self._set_info("Paste a YouTube link, then press CHECK VIDEO. The real list of available qualities appears below.")

        self._lab(4, 0, "▶", "Start time", C["green"])
        self.start_var = tk.StringVar(value="00:00:00")
        self.start_entry = ttk.Entry(g, textvariable=self.start_var, width=14)
        self.start_entry.grid(row=4, column=1, sticky="w")
        tip(self.start_entry, "Where the recording starts: HH:MM:SS, MM:SS or seconds. Fractions work too (10:13.48). Use PICK FRAMES to choose the exact frame.")
        self._lab(4, 2, "■", "End time", C["orange"])
        self.end_var = tk.StringVar(value="00:01:00")
        self.end_entry = ttk.Entry(g, textvariable=self.end_var, width=14)
        self.end_entry.grid(row=4, column=3, sticky="w")
        tip(self.end_entry, "Where the recording ends (same formats as START).")
        self.len_lbl = ttk.Label(g, text="", style="Muted.TLabel")
        self.len_lbl.grid(row=4, column=4, sticky="w", padx=8)
        for v in (self.start_var, self.end_var):
            v.trace_add("write", lambda *a: self._update_len())
        self._update_len()

        self._lab(5, 0, "★", "Quality", C["yellow"])
        self.quality_var = tk.StringVar()
        self.quality_combo = ttk.Combobox(g, textvariable=self.quality_var, state="readonly")
        self.quality_combo.grid(row=5, column=1, columnspan=4, sticky="we", pady=3)
        tip(self.quality_combo, "Only qualities that really exist for this video are listed after CHECK VIDEO.")
        self._fill_qualities([])

        self._lab(6, 0, "◆", "Codec", C["pink"])
        self.codec_var = tk.StringVar(value=self._key(CODECS, rs.get("default_codec", "auto")))
        ttk.Combobox(g, textvariable=self.codec_var, values=list(CODECS), state="readonly", width=34).grid(row=6, column=1, sticky="we", padx=(0, 10), pady=3)
        self._lab(6, 2, "⚡", "Speed", C["cyan"])
        self.speed_var = tk.StringVar(value=self._key(SPEEDS, float(rs.get("capture_speed", 1.0))))
        ttk.Combobox(g, textvariable=self.speed_var, values=list(SPEEDS), state="readonly", width=26).grid(row=6, column=3, sticky="we", columnspan=2, pady=3)

        self._lab(7, 0, "⚙", "Engine", C["violet"])
        self.engine_var = tk.StringVar(value=self._key(ENGINES, rs.get("default_engine", "auto")))
        ttk.Combobox(g, textvariable=self.engine_var, values=list(ENGINES), state="readonly", width=34).grid(row=7, column=1, sticky="we", padx=(0, 10), pady=3)
        self._lab(7, 2, "✂", "Cut", C["orange"])
        self.cut_var = tk.StringVar(value=self._key(CUTS, rs.get("default_cut_mode", "exact")))
        ttk.Combobox(g, textvariable=self.cut_var, values=list(CUTS), state="readonly", width=26).grid(row=7, column=3, sticky="we", columnspan=2, pady=3)

        self._lab(8, 0, "▣", "Format", C["blue"])
        fmt_row = ttk.Frame(g)
        fmt_row.grid(row=8, column=1, columnspan=4, sticky="w")
        self.format_var = tk.StringVar(value=rs.get("default_format", "MKV"))
        ttk.Combobox(fmt_row, textvariable=self.format_var, values=["MKV", "MP4"], state="readonly", width=8).pack(side="left")
        self.verify_var = tk.BooleanVar(value=bool(rs.get("verify_decode", True)))
        ttk.Checkbutton(fmt_row, text="  Verify by decoding the whole clip afterwards", variable=self.verify_var).pack(side="left", padx=12)

        self._lab(9, 0, "▤", "Output", C["green"])
        self.output_var = tk.StringVar(value=rs.get("output_directory") or self.app.settings["recording"]["output_directory"])
        ttk.Entry(g, textvariable=self.output_var).grid(row=9, column=1, columnspan=3, sticky="we", pady=3)
        ttk.Button(g, text="Browse", command=self._browse).grid(row=9, column=4, sticky="w", padx=6)

        btns = tk.Frame(g, bg=C["bg"])
        btns.grid(row=10, column=0, columnspan=5, sticky="w", pady=(8, 2))
        self.start_btn = GradientButton(btns, "●  START RECORDING  (Ctrl+Enter)", self._on_start, colors=("#ef4444", "#f59e0b"), width=280, height=38)
        self.start_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = GradientButton(btns, "■  STOP  (Esc)", self._on_stop, colors=("#64748b", "#475569"), width=120, height=38)
        self.stop_btn.pack(side="left", padx=(0, 8))
        self.stop_btn.set_enabled(False)
        tip(self.start_btn, "Download the chosen part, cut it exactly, encode and verify it. Shortcut: Ctrl+Enter.")
        tip(self.stop_btn, "Stop the running job (Esc).")
        GradientButton(btns, "🔑  Sign-in", self._on_signin, colors=("#8b5cf6", "#ec4899"), width=110, height=38).pack(side="left", padx=(0, 8))
        b = GradientButton(btns, "📂  Folder", self._open_folder, colors=("#10b981", "#06b6d4"), width=100, height=38)
        b.pack(side="left", padx=(0, 8))
        tip(b, "Open the output folder.")
        b = GradientButton(btns, "🧪  Self-test", self._on_selftest, colors=("#f59e0b", "#84cc16"), width=110, height=38)
        b.pack(side="left", padx=(0, 8))
        tip(b, "Checks the whole recording chain offline with a generated test film (no YouTube needed).")
        self.sim_btn = GradientButton(btns, "🔮  Simulate", self._on_simulate, colors=("#06b6d4", "#8b5cf6"), width=110, height=38)
        self.sim_btn.pack(side="left", padx=(0, 8))
        tip(self.sim_btn, "Dry run: picks the streams, finds the exact bytes, shows file size, rough time and the file name - but downloads and encodes NOTHING.")
        self.pick_btn = GradientButton(btns, "🎞  Pick frames", self._on_pick_frames, colors=("#ec4899", "#f59e0b"), width=130, height=38)
        self.pick_btn.pack(side="left")
        tip(self.pick_btn, "Shows a frame of the video with a timeline. Left/Right arrow keys move ONE frame. Then 'Use as START / END' fills the times exactly.")

        self.progress = ttk.Progressbar(g, mode="determinate", maximum=1000)
        self.progress.grid(row=11, column=0, columnspan=5, sticky="we", pady=(6, 2))
        self.phase_lbl = ttk.Label(g, text="Idle.", style="Muted.TLabel")
        self.phase_lbl.grid(row=12, column=0, columnspan=5, sticky="w")

        self.bind_all("<<PrimaryAction>>", lambda e: self._on_start() if self._visible() else None)
        self.bind_all("<<CancelAction>>", lambda e: self._on_stop() if self._visible() else None)
        self.bind_all("<<CheckAction>>", lambda e: self._on_check() if self._visible() else None)

    @staticmethod
    def _key(mapping: dict, value) -> str:
        for k, v in mapping.items():
            if v == value:
                return k
        return next(iter(mapping))

    def _visible(self) -> bool:
        try:
            return self.winfo_ismapped()
        except Exception:
            return False

    # -------------------------------------------------------------- helpers
    def _drain(self):
        try:
            while True:
                fn = self._ui_q.get_nowait()
                fn()
        except queue.Empty:
            pass
        self.after(100, self._drain)

    def ui(self, fn):
        self._ui_q.put(fn)

    def _set_info(self, text: str):
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        self.info.insert("1.0", text)
        self.info.configure(state="disabled")

    def _fill_qualities(self, options: list[ytdlp_manager.QualityOption]):
        self.q_map = {}
        if options:
            for o in options:
                self.q_map[o.label] = o.height
        else:
            for label, h in FALLBACK_LADDER:
                self.q_map[label] = h
        labels = list(self.q_map)
        self.quality_combo.configure(values=labels)
        self.quality_var.set(labels[0])

    def _meta_matches(self) -> bool:
        """The details read by CHECK VIDEO belong to the link that is in the box NOW (v2.2: they used to be reused for any link)."""
        try:
            return bool(self.metadata) and extract_video_id(self.url_var.get().strip()) == self.metadata_vid
        except ValueError:
            return False

    def _url_changed(self):
        if self.metadata and not self._meta_matches():
            self.metadata = None
            self.metadata_vid = ""
            self._fill_qualities([])
            self._set_info("The link changed - press CHECK VIDEO (F5) to read this video's details and qualities.")

    def _update_len(self):
        try:
            d = parse_timestamp_f(self.end_var.get()) - parse_timestamp_f(self.start_var.get())
            self.len_lbl.configure(text=f"clip length: {format_timestamp_f(d)[:-4] if d == int(d) else format_timestamp_f(d)}" if d > 0 else "end must be after start")
        except Exception:
            self.len_lbl.configure(text="")

    def _browse(self):
        p = filedialog.askdirectory(title="Select output folder")
        if p:
            self.output_var.set(p)

    def _open_folder(self):
        p = self.output_var.get()
        Path(p).mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(p)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", p])
            else:
                subprocess.Popen(["xdg-open", p])
        except Exception as e:
            messagebox.showerror("Open folder", str(e))

    def _set_busy(self, busy: bool):
        self.busy = busy
        self.start_btn.set_enabled(not busy)
        self.check_btn.set_enabled(not busy)
        self.stop_btn.set_enabled(busy)
        self.stop_btn.colors = ("#ef4444", "#b91c1c") if busy else ("#64748b", "#475569")
        self.stop_btn._draw()

    def _status(self, msg: str):
        self.ui(lambda: self.phase_lbl.configure(text=msg[:170]))

    def _progress(self, frac: float, label: str):
        base = {"capturing": (0.0, 0.55), "recording": (0.0, 0.7), "capture done": (0.55, 0.0), "encoding": (0.55, 0.35),
                "copying": (0.55, 0.35), "verifying": (0.9, 0.1)}.get(label)
        if label == "done":
            val = 1.0
        elif base is None:
            return
        else:
            val = base[0] + base[1] * max(0.0, min(1.0, frac))
        self.ui(lambda: self.progress.configure(value=val * 1000))

    # ----------------------------------------------------------------- check
    def _on_check(self):
        if self.busy:
            return
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("Check video", "Paste a YouTube link first.")
            return
        try:
            extract_video_id(url)
        except ValueError as e:
            messagebox.showwarning("Check video", str(e))
            return
        tools = self.app.get_tool_paths()
        if not tools.get("yt_dlp"):
            messagebox.showerror("yt-dlp missing", "yt-dlp was not found (needed only to list the qualities). "
                                 "Set its path in SETTINGS, or just continue with the standard quality list.")
            return
        self._set_busy(True)
        self._set_info("Reading the video details from YouTube (can take 5-30 s)...")
        yt = tools["yt_dlp"]

        def work():
            t0 = time.monotonic()
            try:
                meta = ytdlp_manager.fetch_metadata(yt, url)
                opts = ytdlp_manager.quality_options(meta)
                self.ui(lambda: self._check_ok(meta, opts, time.monotonic() - t0))
            except Exception as e:
                logger.exception("check video failed")
                err_text = str(e)
                self.ui(lambda: self._check_failed(err_text))
        threading.Thread(target=work, daemon=True).start()

    def _check_ok(self, meta, opts, took):
        self.metadata = meta
        try:
            self.metadata_vid = extract_video_id(self.url_var.get().strip())
        except ValueError:
            self.metadata_vid = ""
        self._fill_qualities(opts)
        fams = sorted({c for o in opts for c in o.codecs})
        self._set_info(
            f"Title:      {meta.title}\nDuration:   {format_timestamp(meta.duration_seconds)}   "
            f"(live now: {'YES' if meta.is_live else 'no'})\nBest:       {opts[1].label if len(opts) > 1 else opts[0].label}\n"
            f"Codecs:     {', '.join(fams) or '?'}\nQualities:  {len(opts) - 1} found - choose below (read in {took:.0f}s)")
        self._set_busy(False)
        logger.info("Check OK: %s | %d quality options", meta.title, len(opts) - 1)

    def _check_failed(self, err: str):
        self._set_info("Could not read the video details:\n" + err[-600:] +
                       "\n\nYou can still record: the standard quality list is shown and the player confirms the real quality.")
        self._fill_qualities([])
        self._set_busy(False)

    # ----------------------------------------------------------------- start
    def _on_simulate(self):
        self._on_start(dry_run=True)

    def _on_start(self, dry_run: bool = False):
        if self.busy:
            return
        url = self.url_var.get().strip()
        try:
            extract_video_id(url)
            s = parse_timestamp_f(self.start_var.get())
            e = parse_timestamp_f(self.end_var.get())
        except (ValueError, TimestampError) as err:
            messagebox.showwarning("Check input", str(err))
            return
        if e - s < 1:
            messagebox.showwarning("Check input", "End time must be after the start time.")
            return
        meta_ok = self._meta_matches()
        if meta_ok and self.metadata.duration_seconds and e > self.metadata.duration_seconds + 1:
            messagebox.showwarning("Check input", f"End time is beyond the video length ({format_timestamp(self.metadata.duration_seconds)}).")
            return
        tools = self.app.get_tool_paths()
        if not tools.get("ffmpeg") or not tools.get("ffprobe"):
            messagebox.showerror("FFmpeg missing", "FFmpeg/FFprobe were not found. Set their paths in SETTINGS.")
            return
        rs = self.app.settings.get("record", {})
        job = RecordJob(
            url=url, start_sec=float(s), end_sec=float(e), output_dir=self.output_var.get(),
            title=self.metadata.title if meta_ok else "video",
            custom_name=self.name_var.get().strip(), dry_run=dry_run,
            min_height=int(rs.get("min_height", 1080)), min_height_strict=bool(rs.get("min_height_strict", True)),
            formats_override=(self.metadata.formats if meta_ok and getattr(self.metadata, "formats", None) else None),
            quality_height=self.q_map.get(self.quality_var.get(), 0), codec_mode=CODECS[self.codec_var.get()],
            engine=ENGINES[self.engine_var.get()], output_format=self.format_var.get(), cut_mode=CUTS[self.cut_var.get()],
            filename_prefix=self.app.settings["recording"].get("filename_prefix", ""), pad_before=float(rs.get("pad_before", 12)),
            pad_after=float(rs.get("pad_after", 6)), capture_speed=SPEEDS[self.speed_var.get()],
            keep_temp=bool(rs.get("keep_temp", False)), verify_decode=self.verify_var.get(), ffmpeg=tools["ffmpeg"],
            ffprobe=tools["ffprobe"], browser_path=rs.get("browser_path", ""), x264_preset=rs.get("x264_preset", "medium"),
            hw_preference=self.app.settings["advanced"].get("hardware_acceleration", "auto"),
            keep_browser_open=bool(rs.get("keep_browser_open", False)), yt_dlp=tools.get("yt_dlp", ""),
            window_mode=rs.get("window_mode", "hidden"))
        self.cancel_event = threading.Event()
        self._set_busy(True)
        self.progress.configure(value=0)
        logger.info("=== RECORD job%s: %s", " (SIMULATION)" if dry_run else "",
                    {k: (v if k != "formats_override" else f"<{len(v)} formats from CHECK VIDEO>" if v else None) for k, v in job.__dict__.items()})

        def work():
            res = record_clip(job, self._status, self._progress, self.cancel_event)
            self.ui(lambda: self._finished(res))
        threading.Thread(target=work, daemon=True).start()

    def _on_stop(self):
        if self.busy:
            logger.warning("Stop requested by user")
            self.cancel_event.set()
            self._status("Stopping...")

    def _finished(self, res):
        self._set_busy(False)
        if res.success and res.report.get("simulation"):
            self.phase_lbl.configure(text="Simulation finished - nothing was downloaded.")
            messagebox.showinfo("Simulation (nothing was downloaded)", "\n".join(res.report.get("lines", [])))
            return
        if res.success:
            v = res.report.get("validation", {}).get("details", {})
            self.phase_lbl.configure(text=f"Finished: {res.output_path}")
            messagebox.showinfo("Recording finished",
                                f"Saved:\n{res.output_path}\n\nEngine: {res.engine_used}\nPicture: {v.get('width')}x{v.get('height')} "
                                f"@ {v.get('fps')} fps ({v.get('video_codec')}) - {v.get('size_mb')} MB\n"
                                f"Every verification check passed.\nProof report:\n{res.report_path}")
        else:
            self.phase_lbl.configure(text="Failed: " + (res.error or "")[:150])
            if res.error != "Cancelled by user":
                messagebox.showerror("Recording failed", (res.error or "unknown error")[-1500:] +
                                     "\n\nThe full log is in the logs folder - please send it for analysis.")

    # ------------------------------------------------------------ frame picker
    def _on_pick_frames(self):
        if self.busy:
            return
        if not self._meta_matches() or not getattr(self.metadata, "formats", None):
            messagebox.showinfo("Pick frames", "Press CHECK VIDEO first (it reads the stream list the preview needs).")
            return
        tools = self.app.get_tool_paths()
        if not tools.get("ffmpeg"):
            messagebox.showerror("FFmpeg missing", "FFmpeg was not found. Set its path in SETTINGS.")
            return
        try:
            t0 = parse_timestamp_f(self.start_var.get())
        except (ValueError, TimestampError):
            t0 = 0.0
        self._set_info(self.info.get("1.0", "end").strip() + "\n\nOpening the frame picker ...")
        height = self.q_map.get(self.quality_var.get(), 0)
        codec = CODECS[self.codec_var.get()]
        formats = self.metadata.formats
        dur = float(self.metadata.duration_seconds or 0)

        def work():
            try:
                pk = FramePeeker(tools["ffmpeg"], formats, min(height or 1080, 1080) if height else 1080, "h264" if codec == "auto" else codec,
                                 APP_ROOT / "temp" / "peek_record", lambda m: logger.info(m), yt_dlp=tools.get("yt_dlp", ""),
                                 url=self.url_var.get().strip(), min_height=int(self.app.settings["record"].get("min_height", 1080)),
                                 min_strict=bool(self.app.settings["record"].get("min_height_strict", True)))
                pk.open()
                self.ui(lambda: PickerWindow(self.app, pk, 0.0, dur or pk.duration, t0,
                                             lambda t: self.start_var.set(_clean_t(t)),
                                             lambda t: self.end_var.set(_clean_t(t)),
                                             APP_ROOT / "temp" / "peek_record"))
            except Exception as e:
                logger.exception("frame picker failed")
                err = str(e)
                self.ui(lambda: messagebox.showerror("Pick frames", err[-800:]))
        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------- side buttons
    def _on_signin(self):
        from core.browser_session import find_browser
        rs = self.app.settings.get("record", {})
        path = find_browser(rs.get("browser_path", ""))
        if not path:
            messagebox.showerror("Browser", "No Brave/Chrome/Edge found. Set the browser path in SETTINGS.")
            return
        open_signin_browser(path)
        messagebox.showinfo("Sign-in browser",
                            "A browser window opened with the recorder's own profile.\n\n1. Sign in to YouTube (and solve any check).\n"
                            "2. CLOSE that window.\n3. Record as usual - the login is remembered.\n\n"
                            "Do this once; it avoids bot checks and ads.")

    def _on_selftest(self):
        if self.busy:
            return
        tools = self.app.get_tool_paths()
        rs = self.app.settings.get("record", {})
        from core.browser_session import find_browser
        path = find_browser(rs.get("browser_path", ""))
        if not tools.get("ffmpeg") or not path:
            messagebox.showerror("Self-test", "FFmpeg and a Brave/Chrome/Edge browser are needed.")
            return
        self._set_busy(True)
        self.cancel_event = threading.Event()
        work_root = APP_ROOT / "selftest_work"

        def work():
            res = selftest.run_selftest(tools["ffmpeg"], tools["ffprobe"], path, work_root, self._status, self._progress,
                                        self.cancel_event, self.app.settings["advanced"].get("hardware_acceleration", "auto"),
                                        rs.get("x264_preset", "veryfast"))
            lines = "\n".join(("PASS  " if s["ok"] else "FAIL  ") + s["step"] + ("   " + s["detail"][:90] if not s["ok"] else "")
                              for s in res["steps"])
            self.ui(lambda: (self._set_busy(False), messagebox.showinfo(
                "Self-test " + ("PASSED" if res["ok"] else "FAILED"), lines)))
        threading.Thread(target=work, daemon=True).start()
