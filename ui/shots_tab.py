"""SCREENSHOTS tab (v2.2): link + time range -> the sharpest, steadiest, most different frames, lossless PNG, optional crop."""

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

from core import direct_engine, ytdlp_manager
from core.frame_peek import FramePeeker
from core.record_models import ShotJob, extract_video_id
from core.screenshot_engine import run_screenshots
from ui.preview import FramePreview
from ui.theme import C, GradientButton, section_title, style_text
from ui.widgets import enable_text_drop, tip
from utils.config import APP_ROOT
from utils.logging_setup import get_logger
from utils.timestamps import TimestampError, format_timestamp_f, parse_timestamp_f

logger = get_logger()
FALLBACK_LADDER = [("Best available", 0), ("2160p", 2160), ("1440p", 1440), ("1080p", 1080), ("720p", 720)]


def _clean_t(t: float) -> str:
    return format_timestamp_f(t).rstrip("0").rstrip(".")


class ShotsTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(14, 8))
        self.app = app
        self.metadata = None
        self.metadata_vid = ""
        self.q_map: dict[str, int] = {}
        self.peeker: FramePeeker | None = None
        self.cancel_event = threading.Event()
        self.busy = False
        self._results: list[dict] = []
        self._ui_q: "queue.Queue" = queue.Queue()
        self._build()
        self.after(100, self._drain)

    # ------------------------------------------------------------------ UI
    def _lab(self, row, col, icon, text, color):
        section_title(self, icon, text, color).grid(row=row, column=col, sticky="w", pady=3, padx=(0, 8))

    def _build(self):
        sh = self.app.settings.get("shots", {})
        g = self
        g.columnconfigure(1, weight=1)
        g.columnconfigure(3, weight=1)

        self._lab(0, 0, "●", "YouTube link", C["red"])
        self.url_var = tk.StringVar()
        e = ttk.Entry(g, textvariable=self.url_var)
        e.grid(row=0, column=1, columnspan=4, sticky="we", pady=3)
        tip(e, "Paste the YouTube link (or drag a link onto this box).")
        enable_text_drop(e, lambda t: self.url_var.set(t), logger)
        self.url_var.trace_add("write", lambda *a: self._url_changed())

        row = ttk.Frame(g)
        row.grid(row=1, column=1, columnspan=4, sticky="w", pady=(2, 4))
        self.check_btn = GradientButton(row, "🔍  CHECK VIDEO  (F5)", self._on_check, colors=("#2563eb", "#06b6d4"), width=190, height=32)
        self.check_btn.pack(side="left", padx=(0, 8))
        tip(self.check_btn, "Reads the title, length and the available qualities. Nothing is downloaded.")
        self.load_btn = GradientButton(row, "🖼  LOAD PREVIEW", self._on_load_preview, colors=("#ec4899", "#f59e0b"), width=170, height=32)
        self.load_btn.pack(side="left", padx=(0, 8))
        tip(self.load_btn, "Shows a frame of the video with a timeline and the crop box. Only a tiny piece of the video is fetched.")

        self._lab(2, 0, "✎", "Name", C["pink"])
        self.name_var = tk.StringVar()
        e = ttk.Entry(g, textvariable=self.name_var)
        e.grid(row=2, column=1, columnspan=4, sticky="we", pady=3)
        tip(e, "Name for the screenshot folder and files, e.g.  Bhardo Jholi Meri Ya Muhammad  (Roman letters). Empty = the video title.")

        self.info = tk.Text(g, height=3, state="disabled", wrap="word")
        style_text(self.info)
        self.info.grid(row=3, column=0, columnspan=5, sticky="we", pady=3)
        self._set_info("Paste a link, press CHECK VIDEO, type the times (for example 10:13 to 15:20) and press FIND BEST SCREENSHOTS.")

        self._lab(4, 0, "▶", "From", C["green"])
        self.start_var = tk.StringVar(value="00:00:00")
        self.start_entry = ttk.Entry(g, textvariable=self.start_var, width=14)
        self.start_entry.grid(row=4, column=1, sticky="w")
        tip(self.start_entry, "Start of the part to search (HH:MM:SS, MM:SS, seconds; fractions allowed).")
        self._lab(4, 2, "■", "To", C["orange"])
        self.end_var = tk.StringVar(value="00:01:00")
        self.end_entry = ttk.Entry(g, textvariable=self.end_var, width=14)
        self.end_entry.grid(row=4, column=3, sticky="w")
        tip(self.end_entry, "End of the part to search.")
        self.len_lbl = ttk.Label(g, text="", style="Muted.TLabel")
        self.len_lbl.grid(row=4, column=4, sticky="w", padx=8)
        for v in (self.start_var, self.end_var):
            v.trace_add("write", lambda *a: self._update_len())
        self._update_len()

        self._lab(5, 0, "★", "Quality", C["yellow"])
        self.quality_var = tk.StringVar()
        self.quality_combo = ttk.Combobox(g, textvariable=self.quality_var, state="readonly")
        self.quality_combo.grid(row=5, column=1, sticky="we", pady=3, padx=(0, 10))
        tip(self.quality_combo, "Picture size of the screenshots = the video's own size at this quality. Nothing is scaled. Best available = sharpest possible.")
        self._fill_qualities([])
        self._lab(5, 2, "#", "How many", C["cyan"])
        cnt = ttk.Frame(g)
        cnt.grid(row=5, column=3, columnspan=2, sticky="w")
        self.min_var = tk.StringVar(value=str(sh.get("min_count", 3)))
        self.max_var = tk.StringVar(value=str(sh.get("max_count", 12)))
        ttk.Label(cnt, text="min").pack(side="left")
        a = ttk.Spinbox(cnt, from_=1, to=200, textvariable=self.min_var, width=5)
        a.pack(side="left", padx=(4, 12))
        ttk.Label(cnt, text="max").pack(side="left")
        b = ttk.Spinbox(cnt, from_=1, to=200, textvariable=self.max_var, width=5)
        b.pack(side="left", padx=4)
        tip(a, "At least this many screenshots (as long as the range has enough different, usable frames).")
        tip(b, "At most this many. Fewer are saved when there are not that many really good, different moments.")

        self._lab(6, 0, "▤", "Output", C["green"])
        self.output_var = tk.StringVar(value=sh.get("output_directory") or self.app.settings["record"].get("output_directory")
                                       or self.app.settings["recording"]["output_directory"])
        ttk.Entry(g, textvariable=self.output_var).grid(row=6, column=1, columnspan=3, sticky="we", pady=3)
        ttk.Button(g, text="Browse", command=self._browse).grid(row=6, column=4, sticky="w", padx=6)

        self.preview = FramePreview(g, APP_ROOT / "temp" / "peek_shots", show_crop=True,
                                    on_set_start=lambda t: self.start_var.set(_clean_t(t)),
                                    on_set_end=lambda t: self.end_var.set(_clean_t(t)))
        self.preview.grid(row=7, column=0, columnspan=5, pady=(6, 4))
        face_row = ttk.Frame(g)
        face_row.grid(row=13, column=0, columnspan=5, sticky="w")
        nav = ttk.Frame(g)
        nav.grid(row=8, column=0, columnspan=5, sticky="w")
        for txt, fn, hint in (("⇤ Go to FROM", lambda: self._goto(self.start_var), "Show the frame at the FROM time."),
                              ("Go to TO ⇥", lambda: self._goto(self.end_var), "Show the frame at the TO time.")):
            bt = ttk.Button(nav, text=txt, command=fn)
            bt.pack(side="left", padx=(0, 6))
            tip(bt, hint)

        self.faces_var = tk.BooleanVar(value=bool(sh.get("use_faces", True)))
        self.prefer_var = tk.BooleanVar(value=bool(sh.get("prefer_faces", True)))
        cb = ttk.Checkbutton(nav, text="  👤 Rate faces (eyes open, natural expression)", variable=self.faces_var)
        cb.pack(side="left", padx=(16, 6))
        tip(cb, "Uses the MediaPipe Face Landmarker model (downloaded once, ~3.7 MB): a shot where the eyes are closed, the mouth is wide open "
                "mid-word, the person looks away or the face is soft is rated down. Off = sharpness / steadiness only.")
        cb2 = ttk.Checkbutton(nav, text="Prefer people", variable=self.prefer_var)
        cb2.pack(side="left")
        tip(cb2, "Shots with a good face rank above equally sharp shots without people.")

        btns = tk.Frame(g, bg=C["bg"])
        btns.grid(row=9, column=0, columnspan=5, sticky="w", pady=(8, 2))
        self.start_btn = GradientButton(btns, "📸  FIND BEST SCREENSHOTS  (Ctrl+Enter)", self._on_start, colors=("#8b5cf6", "#ec4899"), width=330, height=38)
        self.start_btn.pack(side="left", padx=(0, 8))
        tip(self.start_btn, "Downloads only the chosen part, scans it for sharp, steady, different frames and saves them as lossless PNG.")
        self.stop_btn = GradientButton(btns, "■  STOP  (Esc)", self._on_stop, colors=("#64748b", "#475569"), width=120, height=38)
        self.stop_btn.pack(side="left", padx=(0, 8))
        self.stop_btn.set_enabled(False)
        fb = GradientButton(btns, "📂  Folder", self._open_folder, colors=("#10b981", "#06b6d4"), width=100, height=38)
        fb.pack(side="left")
        tip(fb, "Open the screenshots folder.")

        self.progress = ttk.Progressbar(g, mode="determinate", maximum=1000)
        self.progress.grid(row=10, column=0, columnspan=5, sticky="we", pady=(6, 2))
        self.phase_lbl = ttk.Label(g, text="Idle.", style="Muted.TLabel")
        self.phase_lbl.grid(row=11, column=0, columnspan=5, sticky="w")

        res = ttk.LabelFrame(g, text="Chosen screenshots  (double-click one to see that frame in the preview)")
        res.grid(row=12, column=0, columnspan=5, sticky="we", pady=(8, 0))
        res.columnconfigure(0, weight=1)
        self.listbox = tk.Listbox(res, height=6, bg=C["field"], fg=C["text"], selectbackground=C["violet"], font=("Consolas", 9),
                                  highlightthickness=1, highlightbackground=C["line"], relief="flat")
        self.listbox.grid(row=0, column=0, sticky="we", padx=4, pady=4)
        self.listbox.bind("<Double-Button-1>", lambda e: self._jump_to_selected())
        self.listbox.bind("<Return>", lambda e: self._jump_to_selected())

        self.bind_all("<<PrimaryAction>>", lambda e: self._on_start() if self._visible() else None, add="+")
        self.bind_all("<<CancelAction>>", lambda e: self._on_stop() if self._visible() else None, add="+")
        self.bind_all("<<CheckAction>>", lambda e: self._on_check() if self._visible() else None, add="+")

    # -------------------------------------------------------------- helpers
    def _visible(self) -> bool:
        try:
            return self.winfo_ismapped()
        except Exception:
            return False

    def _drain(self):
        try:
            while True:
                self._ui_q.get_nowait()()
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

    def _fill_qualities(self, options):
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
        try:
            return bool(self.metadata) and extract_video_id(self.url_var.get().strip()) == self.metadata_vid
        except ValueError:
            return False

    def _url_changed(self):
        if self.metadata and not self._meta_matches():
            self.metadata, self.metadata_vid, self.peeker = None, "", None
            self._fill_qualities([])
            self._set_info("The link changed - press CHECK VIDEO (F5) to read this video's details.")

    def _update_len(self):
        try:
            d = parse_timestamp_f(self.end_var.get()) - parse_timestamp_f(self.start_var.get())
            self.len_lbl.configure(text=f"range: {format_timestamp_f(d)}" if d > 0 else "end must be after start")
        except Exception:
            self.len_lbl.configure(text="")

    def _browse(self):
        p = filedialog.askdirectory(title="Select output folder")
        if p:
            self.output_var.set(p)

    def _open_folder(self):
        p = Path(self._last_folder() or (Path(self.output_var.get()) / "screenshots"))
        p.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(p))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(p)])
            else:
                subprocess.Popen(["xdg-open", str(p)])
        except Exception as e:
            messagebox.showerror("Open folder", str(e))

    def _last_folder(self) -> str | None:
        return str(Path(self._results[0]["path"]).parent) if self._results else None

    def _set_busy(self, busy: bool):
        self.busy = busy
        self.start_btn.set_enabled(not busy)
        self.check_btn.set_enabled(not busy)
        self.load_btn.set_enabled(not busy)
        self.stop_btn.set_enabled(busy)
        self.stop_btn.colors = ("#ef4444", "#b91c1c") if busy else ("#64748b", "#475569")
        self.stop_btn._draw()

    def _status(self, msg: str):
        self.ui(lambda: self.phase_lbl.configure(text=msg[:170]))

    def _progress(self, frac: float, label: str):
        self.ui(lambda: self.progress.configure(value=max(0.0, min(1.0, frac)) * 1000))

    def _goto(self, var):
        try:
            self.preview._go_abs(parse_timestamp_f(var.get()))
        except (ValueError, TimestampError) as e:
            messagebox.showwarning("Time", str(e))

    # ----------------------------------------------------------------- check
    def _on_check(self):
        if self.busy:
            return
        url = self.url_var.get().strip()
        try:
            extract_video_id(url)
        except ValueError as e:
            messagebox.showwarning("Check video", str(e))
            return
        tools = self.app.get_tool_paths()
        if not tools.get("yt_dlp"):
            messagebox.showerror("yt-dlp missing", "yt-dlp was not found. Set its path in SETTINGS.")
            return
        self._set_busy(True)
        self._set_info("Reading the video details from YouTube (can take 5-30 s)...")
        yt = tools["yt_dlp"]

        def work():
            t0 = time.monotonic()
            try:
                meta = ytdlp_manager.fetch_metadata(yt, url)
                opts = ytdlp_manager.quality_options(meta)
                self.ui(lambda: self._check_ok(meta, opts, time.monotonic() - t0, url))
            except Exception as e:
                logger.exception("check video failed (screenshots)")
                err = str(e)
                self.ui(lambda: self._check_failed(err))
        threading.Thread(target=work, daemon=True).start()

    def _check_ok(self, meta, opts, took, url):
        self.metadata = meta
        try:
            self.metadata_vid = extract_video_id(url)
        except ValueError:
            self.metadata_vid = ""
        self._fill_qualities(opts)
        self._set_info(f"Title:      {meta.title}\nDuration:   {_clean_t(meta.duration_seconds)}   (live now: {'YES' if meta.is_live else 'no'})\n"
                       f"Qualities:  {max(0, len(opts) - 1)} found - choose below (read in {took:.0f}s)")
        self._set_busy(False)
        logger.info("Check OK (screenshots): %s", meta.title)

    def _check_failed(self, err: str):
        self._set_info("Could not read the video details:\n" + err[-500:])
        self._set_busy(False)

    # --------------------------------------------------------------- preview
    def _on_load_preview(self):
        if self.busy:
            return
        if not self._meta_matches() or not getattr(self.metadata, "formats", None):
            messagebox.showinfo("Preview", "Press CHECK VIDEO first (it reads the stream list the preview needs).")
            return
        tools = self.app.get_tool_paths()
        if not tools.get("ffmpeg"):
            messagebox.showerror("FFmpeg missing", "FFmpeg was not found. Set its path in SETTINGS.")
            return
        height = self.q_map.get(self.quality_var.get(), 0)
        try:
            t0 = parse_timestamp_f(self.start_var.get())
        except (ValueError, TimestampError):
            t0 = 0.0
        formats, dur, ff = self.metadata.formats, float(self.metadata.duration_seconds or 0), tools["ffmpeg"]
        self._set_busy(True)
        self.phase_lbl.configure(text="Loading the preview ...")

        def work():
            try:
                pk = FramePeeker(ff, formats, height, "quality", APP_ROOT / "temp" / "peek_shots", lambda m: logger.info(m),
                                 min_height=int(self.app.settings["record"].get("min_height", 1080)),
                                 min_strict=bool(self.app.settings["record"].get("min_height_strict", True)),
                                 yt_dlp=tools.get("yt_dlp", ""), url=self.url_var.get().strip())
                pk.open()
                self.ui(lambda: self._preview_ready(pk, dur, t0))
            except Exception as e:
                logger.exception("preview failed")
                err = str(e)
                self.ui(lambda: (self._set_busy(False), messagebox.showerror("Preview", err[-800:])))
        threading.Thread(target=work, daemon=True).start()

    def _preview_ready(self, pk: FramePeeker, dur: float, t0: float):
        self.peeker = pk
        self._set_busy(False)
        self.phase_lbl.configure(text=f"Preview ready ({pk.width}x{pk.height}). Click the picture, then use the Left/Right arrow keys.")
        self.preview.load(pk, 0.0, dur or pk.duration, t0)

    def _jump_to_selected(self):
        sel = self.listbox.curselection()
        if sel and self.peeker and sel[0] < len(self._results):
            self.preview._go_abs(self._results[sel[0]]["time"])

    # ----------------------------------------------------------------- start
    def _on_start(self):
        if self.busy:
            return
        url = self.url_var.get().strip()
        try:
            extract_video_id(url)
            s = parse_timestamp_f(self.start_var.get())
            e = parse_timestamp_f(self.end_var.get())
            mn, mx = int(float(self.min_var.get())), int(float(self.max_var.get()))
        except (ValueError, TimestampError) as err:
            messagebox.showwarning("Check input", str(err))
            return
        if e - s < 1:
            messagebox.showwarning("Check input", "'To' must be at least 1 second after 'From'.")
            return
        if mn < 1 or mx < mn:
            messagebox.showwarning("Check input", "Minimum must be 1 or more and not bigger than the maximum.")
            return
        meta_ok = self._meta_matches()
        if meta_ok and self.metadata.duration_seconds and e > self.metadata.duration_seconds + 1:
            messagebox.showwarning("Check input", f"'To' is beyond the video length ({_clean_t(self.metadata.duration_seconds)}).")
            return
        tools = self.app.get_tool_paths()
        if not tools.get("ffmpeg") or not tools.get("ffprobe"):
            messagebox.showerror("FFmpeg missing", "FFmpeg/FFprobe were not found. Set their paths in SETTINGS.")
            return
        try:
            import numpy  # noqa: F401
        except ImportError:
            messagebox.showerror("numpy missing", "The screenshot finder needs numpy.\nClose the app and start it again with Start_YouTubeRecorder.bat "
                                 "(it installs numpy), or run:  uv pip install numpy")
            return
        crop = self.preview.get_crop()
        if crop and self.peeker and meta_ok:
            try:
                vf, _a, _n = direct_engine.pick_formats(self.metadata.formats, self.q_map.get(self.quality_var.get(), 0), "quality",
                                                       int(self.app.settings["record"].get("min_height", 1080)),
                                                       bool(self.app.settings["record"].get("min_height_strict", True)))
                if vf.get("format_id") != self.peeker.vfmt.get("format_id"):
                    messagebox.showwarning("Crop", "The preview was loaded at a different quality than the one selected now, so the crop box "
                                           "pixels would not match. Press LOAD PREVIEW again, then position the box.")
                    return
            except Exception:
                logger.exception("could not compare preview quality with the selected quality")
        if crop and not self.peeker:
            messagebox.showwarning("Crop", "Load the preview first, so the crop box can be placed on a real frame (or switch cropping off).")
            return
        job = ShotJob(url=url, start_sec=float(s), end_sec=float(e), output_dir=self.output_var.get(), name=self.name_var.get().strip(),
                      title=self.metadata.title if meta_ok else "video", quality_height=self.q_map.get(self.quality_var.get(), 0),
                      codec_mode="quality", min_count=mn, max_count=mx,
                      min_height=int(self.app.settings["record"].get("min_height", 1080)),
                      min_height_strict=bool(self.app.settings["record"].get("min_height_strict", True)),
                      use_faces=self.faces_var.get(), prefer_faces=self.prefer_var.get(), models_dir=str(APP_ROOT / "models"), crop=crop, ffmpeg=tools["ffmpeg"], ffprobe=tools["ffprobe"],
                      yt_dlp=tools.get("yt_dlp", ""), keep_temp=bool(self.app.settings["advanced"].get("keep_temp_files", False)),
                      formats_override=(self.metadata.formats if meta_ok and getattr(self.metadata, "formats", None) else None))
        self.cancel_event = threading.Event()
        self._set_busy(True)
        self.progress.configure(value=0)
        self.listbox.delete(0, "end")
        logger.info("=== SCREENSHOT job: %s", {k: (v if k != "formats_override" else (f"<{len(v)} formats>" if v else None)) for k, v in job.__dict__.items()})

        def work():
            res = run_screenshots(job, self._status, self._progress, self.cancel_event)
            self.ui(lambda: self._finished(res))
        threading.Thread(target=work, daemon=True).start()

    def _on_stop(self):
        if self.busy:
            logger.warning("Stop requested by user (screenshots)")
            self.cancel_event.set()
            self._status("Stopping...")

    def _finished(self, res):
        self._set_busy(False)
        if res.success:
            self._results = res.files
            for i, f in enumerate(res.files, 1):
                self.listbox.insert("end", f"{i:02d}  {_clean_t(f['time']):<14} sharpness {f['sharpness']:<7} motion {f['motion']:<6} {Path(f['path']).name}")
            self.phase_lbl.configure(text=f"Finished: {len(res.files)} screenshots in {res.folder}")
            extra = ("\n\nNote:\n" + "\n".join(res.warnings)) if res.warnings else ""
            messagebox.showinfo("Screenshots finished", f"{len(res.files)} screenshots saved (lossless PNG):\n{res.folder}{extra}\n\nReport:\n{res.report_path}")
        else:
            self.phase_lbl.configure(text="Failed: " + (res.error or "")[:150])
            if res.error != "Cancelled by user":
                messagebox.showerror("Screenshots failed", (res.error or "unknown error")[-1500:] +
                                     "\n\nThe full log is in the logs folder - please send it for analysis.")
