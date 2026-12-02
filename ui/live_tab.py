"""MODE B: Live stream tab."""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from core.recorder import LiveRecorder, RecorderConfig, RecorderResult
from utils.logging_setup import get_logger
from utils.timestamps import TimestampError, validate_range

logger = get_logger()


class LiveTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=12)
        self.app = app
        self.recorder: LiveRecorder | None = None
        self._build()

    def _build(self):
        f = self

        ttk.Label(f, text="YouTube Live URL:").grid(row=0, column=0, sticky="w", pady=3)
        self.url_var = tk.StringVar()
        ttk.Entry(f, textvariable=self.url_var, width=70).grid(row=0, column=1, columnspan=3, sticky="we", padx=4)

        self.mode_var = tk.StringVar(value="live_now")
        ttk.Radiobutton(f, text="Stream is currently live", value="live_now",
                         variable=self.mode_var).grid(row=1, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Radiobutton(f, text="Wait for stream to go live", value="wait",
                         variable=self.mode_var).grid(row=2, column=0, columnspan=2, sticky="w", pady=2)

        ttk.Label(f, text="Stream Start (elapsed, HH:MM:SS):").grid(row=3, column=0, sticky="w", pady=3)
        self.start_var = tk.StringVar(value="00:00:00")
        ttk.Entry(f, textvariable=self.start_var, width=15).grid(row=3, column=1, sticky="w")

        ttk.Label(f, text="Stream End (elapsed, HH:MM:SS):").grid(row=4, column=0, sticky="w", pady=3)
        self.end_var = tk.StringVar(value="00:10:00")
        ttk.Entry(f, textvariable=self.end_var, width=15).grid(row=4, column=1, sticky="w")

        note = ("Note: live streams can't be rewound. Start/End above are treated as elapsed\n"
                "time since this tool connects to the stream (shown as t=0 in the log).")
        ttk.Label(f, text=note, foreground="#666", font=("Segoe UI", 8)).grid(
            row=5, column=0, columnspan=4, sticky="w", pady=(0, 6))

        ttk.Label(f, text="Quality:").grid(row=6, column=0, sticky="w", pady=3)
        self.quality_var = tk.StringVar(value="Best Available")
        ttk.Combobox(f, textvariable=self.quality_var,
                     values=["Best Available", "1080p60", "1080p", "720p60", "720p", "480p", "360p"],
                     state="readonly", width=18).grid(row=6, column=1, sticky="w")

        ttk.Label(f, text="Output:").grid(row=7, column=0, sticky="w", pady=3)
        self.format_var = tk.StringVar(value="MKV")
        ttk.Combobox(f, textvariable=self.format_var, values=["MKV", "MP4", "TS"],
                     state="readonly", width=10).grid(row=7, column=1, sticky="w")

        ttk.Label(f, text="Output Folder:").grid(row=8, column=0, sticky="w", pady=3)
        self.output_var = tk.StringVar(value=self.app.settings["recording"]["output_directory"])
        ttk.Entry(f, textvariable=self.output_var, width=50).grid(row=8, column=1, columnspan=2, sticky="we")
        ttk.Button(f, text="Browse", command=self._browse_output).grid(row=8, column=3, sticky="w")

        btn_row = ttk.Frame(f)
        btn_row.grid(row=9, column=0, columnspan=4, sticky="w", pady=10)
        self.start_btn = ttk.Button(btn_row, text="START RECORDING", command=self._on_start)
        self.start_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = ttk.Button(btn_row, text="STOP RECORDING", command=self._on_stop, state="disabled")
        self.stop_btn.pack(side="left")

        self.progress = ttk.Progressbar(f, mode="indeterminate", length=300)
        self.progress.grid(row=10, column=0, columnspan=4, sticky="we", pady=4)

        self.status_var = tk.StringVar(value="Idle.")
        ttk.Label(f, textvariable=self.status_var, foreground="#333", wraplength=650, justify="left").grid(
            row=11, column=0, columnspan=4, sticky="w")

        f.columnconfigure(1, weight=1)

    def _browse_output(self):
        path = filedialog.askdirectory(title="Select output folder")
        if path:
            self.output_var.set(path)

    def _on_start(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("Missing URL", "Please paste a YouTube Live URL first.")
            return
        try:
            start_sec, end_sec = validate_range(self.start_var.get(), self.end_var.get())
        except TimestampError as e:
            messagebox.showerror("Invalid time range", str(e))
            return

        tools = self.app.get_tool_paths()
        for key in ("streamlink", "ffmpeg", "ffprobe"):
            if not tools.get(key):
                messagebox.showerror("Missing dependency", f"{key} is not configured. Check Settings tab.")
                return

        rec_settings = self.app.settings["recording"]
        cfg = RecorderConfig(
            streamlink_path=tools["streamlink"],
            ffmpeg_path=tools["ffmpeg"],
            ffprobe_path=tools["ffprobe"],
            url=url,
            start_sec=start_sec,
            end_sec=end_sec,
            quality_label=self.quality_var.get(),
            output_format=self.format_var.get(),
            output_dir=self.output_var.get().strip(),
            filename_prefix=rec_settings["filename_prefix"],
            wait_for_live=(self.mode_var.get() == "wait"),
            retry_attempts=int(rec_settings["retry_attempts"]),
            retry_delay_seconds=int(rec_settings["retry_delay_seconds"]),
            auto_reconnect=bool(rec_settings["auto_reconnect"]),
            poll_interval_seconds=int(self.app.settings["advanced"]["live_poll_interval_seconds"]),
        )

        self.recorder = LiveRecorder(
            cfg,
            on_status=lambda msg: self.after(0, lambda m=msg: self.status_var.set(m)),
            on_line=lambda line: None,
        )

        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.progress.start(12)
        self.status_var.set("Starting...")

        def work():
            result = self.recorder.run()
            self.after(0, lambda: self._finished(result))

        threading.Thread(target=work, daemon=True).start()

    def _on_stop(self):
        if self.recorder:
            self.recorder.request_stop()
            self.status_var.set("Stopping...")

    def _finished(self, result: RecorderResult):
        self.progress.stop()
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        if result.success:
            self.status_var.set(f"Done: {result.output_path}")
            messagebox.showinfo("Recording Complete", f"Recording saved to:\n{result.output_path}")
        else:
            self.status_var.set("Recording ended without a complete result.")
            messagebox.showerror("Recording Failed", result.error or "Unknown error")
