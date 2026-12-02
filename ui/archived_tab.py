"""MODE A: Archived / already-recorded video tab."""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from core import downloader, ytdlp_manager
from utils.logging_setup import get_logger
from utils.timestamps import TimestampError, format_timestamp, validate_range

logger = get_logger()


class ArchivedTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=12)
        self.app = app
        self.metadata = None
        self._build()

    def _build(self):
        f = self

        ttk.Label(f, text="YouTube URL:").grid(row=0, column=0, sticky="w", pady=3)
        self.url_var = tk.StringVar()
        ttk.Entry(f, textvariable=self.url_var, width=70).grid(row=0, column=1, columnspan=3, sticky="we", padx=4)

        ttk.Button(f, text="CHECK VIDEO", command=self._on_check).grid(row=1, column=1, sticky="w", pady=6)

        self.info_box = tk.Text(f, height=6, width=80, state="disabled", relief="flat")
        from ui.theme import style_text
        style_text(self.info_box)
        self.info_box.grid(row=2, column=0, columnspan=4, sticky="we", pady=4)

        ttk.Label(f, text="Start Time (HH:MM:SS):").grid(row=3, column=0, sticky="w", pady=3)
        self.start_var = tk.StringVar(value="00:00:00")
        ttk.Entry(f, textvariable=self.start_var, width=15).grid(row=3, column=1, sticky="w")

        ttk.Label(f, text="End Time (HH:MM:SS):").grid(row=4, column=0, sticky="w", pady=3)
        self.end_var = tk.StringVar(value="00:01:00")
        ttk.Entry(f, textvariable=self.end_var, width=15).grid(row=4, column=1, sticky="w")

        ttk.Label(f, text="Quality:").grid(row=5, column=0, sticky="w", pady=3)
        self.quality_var = tk.StringVar(value="Best Available")
        self.quality_combo = ttk.Combobox(f, textvariable=self.quality_var, values=["Best Available"],
                                           state="readonly", width=18)
        self.quality_combo.grid(row=5, column=1, sticky="w")

        ttk.Label(f, text="Output Format:").grid(row=6, column=0, sticky="w", pady=3)
        self.format_var = tk.StringVar(value="MKV")
        ttk.Combobox(f, textvariable=self.format_var, values=["MKV", "MP4", "TS"],
                     state="readonly", width=10).grid(row=6, column=1, sticky="w")

        ttk.Label(f, text="Output Folder:").grid(row=7, column=0, sticky="w", pady=3)
        self.output_var = tk.StringVar(value=self.app.settings["recording"]["output_directory"])
        ttk.Entry(f, textvariable=self.output_var, width=50).grid(row=7, column=1, columnspan=2, sticky="we")
        ttk.Button(f, text="Browse", command=self._browse_output).grid(row=7, column=3, sticky="w")

        self.download_btn = ttk.Button(f, text="DOWNLOAD CLIP", command=self._on_download)
        self.download_btn.grid(row=8, column=1, sticky="w", pady=10)

        self.progress = ttk.Progressbar(f, mode="indeterminate", length=300)
        self.progress.grid(row=9, column=0, columnspan=4, sticky="we", pady=4)

        self.status_var = tk.StringVar(value="Idle.")
        ttk.Label(f, textvariable=self.status_var, foreground="#333").grid(
            row=10, column=0, columnspan=4, sticky="w")

        f.columnconfigure(1, weight=1)

    def _browse_output(self):
        path = filedialog.askdirectory(title="Select output folder")
        if path:
            self.output_var.set(path)

    def _set_info(self, text: str):
        self.info_box.configure(state="normal")
        self.info_box.delete("1.0", "end")
        self.info_box.insert("end", text)
        self.info_box.configure(state="disabled")

    def _on_check(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("Missing URL", "Please paste a YouTube URL first.")
            return
        tools = self.app.get_tool_paths()
        if not tools.get("yt_dlp"):
            messagebox.showerror("yt-dlp not found", "Configure yt-dlp in Settings first.")
            return

        self.status_var.set("Checking video...")
        self.progress.start(12)

        def work():
            try:
                meta = ytdlp_manager.fetch_metadata(tools["yt_dlp"], url)
                self.metadata = meta
                qualities = ytdlp_manager.available_qualities(meta)
                info = (
                    f"Title: {meta.title}\n"
                    f"Duration: {format_timestamp(meta.duration_seconds)}\n"
                    f"Best Quality: {meta.best_height or '?'}p"
                    f"{int(meta.best_fps) if meta.best_fps and meta.best_fps > 30 else ''}\n"
                    f"Video Codec: {meta.video_codec}\n"
                    f"Audio: {meta.audio_codec}\n"
                    f"Live: {meta.is_live}"
                )
                self.after(0, lambda: self._apply_check_result(info, qualities))
            except Exception as e:
                logger.exception("CHECK VIDEO failed")
                err_text = str(e)
                self.after(0, lambda: self._check_failed(err_text))

        threading.Thread(target=work, daemon=True).start()

    def _apply_check_result(self, info: str, qualities: list[str]):
        self.progress.stop()
        self._set_info(info)
        self.quality_combo.configure(values=qualities)
        self.quality_var.set(qualities[0] if qualities else "Best Available")
        self.status_var.set("Video checked. Enter start/end times and click DOWNLOAD CLIP.")

    def _check_failed(self, error: str):
        self.progress.stop()
        self.status_var.set("Check failed.")
        messagebox.showerror("Check Video Failed", error)

    def _on_download(self):
        if self.metadata is None:
            messagebox.showwarning("Check video first", "Click CHECK VIDEO before downloading.")
            return
        try:
            start_sec, end_sec = validate_range(
                self.start_var.get(), self.end_var.get(), self.metadata.duration_seconds
            )
        except TimestampError as e:
            messagebox.showerror("Invalid time range", str(e))
            return

        tools = self.app.get_tool_paths()
        for key in ("yt_dlp", "ffmpeg", "ffprobe"):
            if not tools.get(key):
                messagebox.showerror("Missing dependency", f"{key} is not configured. Check Settings tab.")
                return

        self.download_btn.configure(state="disabled")
        self.progress.start(12)
        self.status_var.set("Starting download...")

        import re as _re
        from core.record_models import RecordJob
        from core.record_service import record_clip
        rs = self.app.settings.get("record", {})
        qm = _re.match(r"\s*(\d{3,4})", self.quality_var.get() or "")
        job = RecordJob(
            url=self.url_var.get().strip(), start_sec=float(start_sec), end_sec=float(end_sec),
            output_dir=self.output_var.get().strip(), title=self.metadata.title, quality_height=int(qm.group(1)) if qm else 0,
            codec_mode="auto", engine="auto", output_format="MP4" if self.format_var.get().upper() == "MP4" else "MKV",
            cut_mode="exact", filename_prefix=self.app.settings["recording"]["filename_prefix"],
            pad_before=float(rs.get("pad_before", 12)), pad_after=float(rs.get("pad_after", 6)),
            keep_temp=self.app.settings["advanced"]["keep_temp_files"], verify_decode=bool(rs.get("verify_decode", True)),
            ffmpeg=tools["ffmpeg"], ffprobe=tools["ffprobe"], browser_path=rs.get("browser_path", ""),
            x264_preset=rs.get("x264_preset", "medium"), hw_preference=self.app.settings["advanced"]["hardware_acceleration"],
            yt_dlp=tools["yt_dlp"], window_mode=rs.get("window_mode", "hidden"))

        def work():
            # The old yt-dlp --download-sections method hung on long streams (ffmpeg seeking in a remote file).
            # This tab now uses the same engines as RECORD: direct segment download first, hidden browser as fallback.
            res = record_clip(job, lambda msg: self.after(0, lambda m=msg: self.status_var.set(m[:160])),
                              lambda f, l: None, None)
            result = downloader.DownloadResult(success=res.success, output_path=res.output_path,
                                               method_used=f"{res.engine_used} engine (verified)", error=res.error)
            self.after(0, lambda: self._download_finished(result))

        threading.Thread(target=work, daemon=True).start()

    def _download_finished(self, result: downloader.DownloadResult):
        self.progress.stop()
        self.download_btn.configure(state="normal")
        if result.success:
            self.status_var.set(f"Done: {result.output_path}")
            messagebox.showinfo("Download Complete",
                                 f"Clip saved to:\n{result.output_path}\n\nMethod: {result.method_used}")
        else:
            self.status_var.set("Download failed.")
            messagebox.showerror("Download Failed", result.error or "Unknown error")
