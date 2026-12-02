"""Settings tab: dependency paths, recording defaults, advanced options."""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from core.dependencies import check_dependencies
from utils.config import load_settings, save_settings
from utils.logging_setup import get_logger

logger = get_logger()


class SettingsTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=12)
        self.app = app
        self.settings = load_settings()
        self.vars: dict[str, tk.Variable] = {}
        self._build()

    def _build(self):
        row = 0
        ttk.Label(self, text="Dependency Paths", font=("Segoe UI", 11, "bold")).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 6))
        row += 1

        for key, label in [
            ("ffmpeg", "FFmpeg .exe"), ("ffprobe", "FFprobe .exe"),
            ("streamlink", "Streamlink .exe"), ("yt_dlp", "yt-dlp .exe"),
        ]:
            ttk.Label(self, text=f"{label}:").grid(row=row, column=0, sticky="w", pady=2)
            var = tk.StringVar(value=self.settings["paths"].get(key, ""))
            self.vars[f"paths.{key}"] = var
            entry = ttk.Entry(self, textvariable=var, width=55)
            entry.grid(row=row, column=1, sticky="we", padx=4)
            ttk.Button(self, text="Browse...", command=lambda k=key: self._browse_path(k)).grid(
                row=row, column=2, padx=2)
            row += 1

        ttk.Button(self, text="Check Dependencies Now", command=self._check_deps).grid(
            row=row, column=0, sticky="w", pady=8)
        self.dep_status = ttk.Label(self, text="", foreground="#9aa3d0")
        self.dep_status.grid(row=row, column=1, columnspan=2, sticky="w")
        row += 1

        ttk.Separator(self).grid(row=row, column=0, columnspan=3, sticky="we", pady=8)
        row += 1

        ttk.Label(self, text="Recorder (browser based - main feature)", font=("Segoe UI", 11, "bold")).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 6))
        row += 1

        ttk.Label(self, text="Browser .exe (blank = auto):").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.StringVar(value=self.settings["record"].get("browser_path", ""))
        self.vars["record.browser_path"] = var
        ttk.Entry(self, textvariable=var, width=55).grid(row=row, column=1, sticky="we", padx=4)
        ttk.Button(self, text="Browse...", command=self._browse_browser).grid(row=row, column=2, padx=2)
        row += 1

        ttk.Label(self, text="Safety padding before / after (s):").grid(row=row, column=0, sticky="w", pady=2)
        pad_row = ttk.Frame(self)
        pad_row.grid(row=row, column=1, sticky="w")
        var = tk.IntVar(value=int(self.settings["record"].get("pad_before", 12)))
        self.vars["record.pad_before"] = var
        ttk.Spinbox(pad_row, from_=4, to=60, textvariable=var, width=6).pack(side="left")
        var = tk.IntVar(value=int(self.settings["record"].get("pad_after", 6)))
        self.vars["record.pad_after"] = var
        ttk.Spinbox(pad_row, from_=2, to=60, textvariable=var, width=6).pack(side="left", padx=8)
        row += 1

        ttk.Label(self, text="x264 preset (CPU fallback):").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.StringVar(value=self.settings["record"].get("x264_preset", "medium"))
        self.vars["record.x264_preset"] = var
        ttk.Combobox(self, textvariable=var, values=["veryfast", "fast", "medium", "slow", "slower"],
                     state="readonly", width=12).grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(self, text="Browser window (browser engines):").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.StringVar(value=self.settings["record"].get("window_mode", "hidden"))
        self.vars["record.window_mode"] = var
        wm = ttk.Frame(self)
        wm.grid(row=row, column=1, sticky="w")
        ttk.Combobox(wm, textvariable=var, values=["hidden", "offscreen", "visible"], state="readonly", width=12).pack(side="left")
        ttk.Label(wm, text="  hidden = no window at all | offscreen = parked out of view | visible = for debugging",
                  style="Muted.TLabel").pack(side="left")
        row += 1

        ttk.Label(self, text="Wi-Fi page port:").grid(row=row, column=0, sticky="w", pady=2)
        pr = ttk.Frame(self)
        pr.grid(row=row, column=1, sticky="w")
        var = tk.IntVar(value=int(self.settings["startup"].get("lan_port", 8765)))
        self.vars["startup.lan_port"] = var
        ttk.Spinbox(pr, from_=1024, to=65535, textvariable=var, width=8).pack(side="left")
        ttk.Label(pr, text="  if it is busy, the next free port is used automatically (restart to apply)",
                  style="Muted.TLabel").pack(side="left")
        row += 1

        var = tk.BooleanVar(value=bool(self.settings["startup"].get("ask_mode", True)))
        self.vars["startup.ask_mode"] = var
        ttk.Checkbutton(self, text="Ask at start-up: GUI only or GUI + Wi-Fi page", variable=var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1

        var = tk.BooleanVar(value=bool(self.settings["record"].get("keep_browser_open", False)))
        self.vars["record.keep_browser_open"] = var
        ttk.Checkbutton(self, text="Leave the recorder browser open after a job", variable=var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1

        var = tk.BooleanVar(value=bool(self.settings["record"].get("keep_temp", False)))
        self.vars["record.keep_temp"] = var
        ttk.Checkbutton(self, text="Keep the working folder (captured segments) after a job - for debugging", variable=var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1

        ttk.Separator(self).grid(row=row, column=0, columnspan=3, sticky="we", pady=8)
        row += 1

        ttk.Label(self, text="Recording Defaults", font=("Segoe UI", 11, "bold")).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 6))
        row += 1

        ttk.Label(self, text="Output Directory:").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.StringVar(value=self.settings["recording"]["output_directory"])
        self.vars["recording.output_directory"] = var
        ttk.Entry(self, textvariable=var, width=55).grid(row=row, column=1, sticky="we", padx=4)
        ttk.Button(self, text="Browse...", command=self._browse_output_dir).grid(row=row, column=2)
        row += 1

        ttk.Label(self, text="Filename Prefix:").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.StringVar(value=self.settings["recording"]["filename_prefix"])
        self.vars["recording.filename_prefix"] = var
        ttk.Entry(self, textvariable=var, width=30).grid(row=row, column=1, sticky="w", padx=4)
        row += 1

        ttk.Label(self, text="Retry Attempts:").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.IntVar(value=self.settings["recording"]["retry_attempts"])
        self.vars["recording.retry_attempts"] = var
        ttk.Spinbox(self, from_=0, to=50, textvariable=var, width=8).grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(self, text="Retry Delay (seconds):").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.IntVar(value=self.settings["recording"]["retry_delay_seconds"])
        self.vars["recording.retry_delay_seconds"] = var
        ttk.Spinbox(self, from_=1, to=600, textvariable=var, width=8).grid(row=row, column=1, sticky="w")
        row += 1

        var = tk.BooleanVar(value=self.settings["recording"]["auto_reconnect"])
        self.vars["recording.auto_reconnect"] = var
        ttk.Checkbutton(self, text="Automatically reconnect on disconnect", variable=var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1

        ttk.Separator(self).grid(row=row, column=0, columnspan=3, sticky="we", pady=8)
        row += 1

        ttk.Label(self, text="Advanced", font=("Segoe UI", 11, "bold")).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 6))
        row += 1

        ttk.Label(self, text="Hardware Acceleration:").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.StringVar(value=self.settings["advanced"]["hardware_acceleration"])
        self.vars["advanced.hardware_acceleration"] = var
        ttk.Combobox(self, textvariable=var, values=["auto", "none", "qsv", "nvenc", "amf"],
                     state="readonly", width=12).grid(row=row, column=1, sticky="w")
        row += 1

        var = tk.BooleanVar(value=self.settings["advanced"]["keep_temp_files"])
        self.vars["advanced.keep_temp_files"] = var
        ttk.Checkbutton(self, text="Keep temporary files after completion", variable=var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1

        ttk.Separator(self).grid(row=row, column=0, columnspan=3, sticky="we", pady=8)
        row += 1
        ttk.Label(self, text="Picture quality floor", font=("Segoe UI", 11, "bold")).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 6))
        row += 1
        ttk.Label(self, text="Never go below (height in pixels):").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.IntVar(value=int(self.settings.get("record", {}).get("min_height", 1080)))
        self.vars["record.min_height"] = var
        ttk.Spinbox(self, from_=144, to=2160, increment=360, textvariable=var, width=7).grid(row=row, column=1, sticky="w")
        row += 1
        var = tk.BooleanVar(value=bool(self.settings.get("record", {}).get("min_height_strict", True)))
        self.vars["record.min_height_strict"] = var
        ttk.Checkbutton(self, text="Refuse the job if the video itself is smaller (otherwise only warn)", variable=var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1
        ttk.Label(self, text="Appearance", font=("Segoe UI", 11, "bold")).grid(row=row, column=0, columnspan=3, sticky="w", pady=(10, 6))
        row += 1
        var = tk.BooleanVar(value=self.settings.get("ui", {}).get("show_log", True))
        self.vars["ui.show_log"] = var
        ttk.Checkbutton(self, text="Show the live log panel at the bottom (the log file is always written)", variable=var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)
        row += 1
        ttk.Label(self, text="Log panel height (lines):").grid(row=row, column=0, sticky="w", pady=2)
        var = tk.IntVar(value=int(self.settings.get("ui", {}).get("log_height", 9)))
        self.vars["ui.log_height"] = var
        ttk.Spinbox(self, from_=3, to=40, textvariable=var, width=6).grid(row=row, column=1, sticky="w")
        row += 1
        var = tk.IntVar(value=int(self.settings.get("shots", {}).get("min_count", 3)))
        ttk.Label(self, text="Screenshots - default minimum / maximum:").grid(row=row, column=0, sticky="w", pady=2)
        self.vars["shots.min_count"] = var
        fr = ttk.Frame(self)
        fr.grid(row=row, column=1, sticky="w")
        ttk.Spinbox(fr, from_=1, to=200, textvariable=var, width=5).pack(side="left")
        var2 = tk.IntVar(value=int(self.settings.get("shots", {}).get("max_count", 12)))
        self.vars["shots.max_count"] = var2
        ttk.Spinbox(fr, from_=1, to=200, textvariable=var2, width=5).pack(side="left", padx=8)
        row += 1

        ttk.Button(self, text="Save Settings", command=self._save).grid(row=row, column=0, pady=12, sticky="w")

        self.columnconfigure(1, weight=1)

    def _browse_path(self, key: str):
        path = filedialog.askopenfilename(title=f"Select {key} executable",
                                           filetypes=[("Executable", "*.exe"), ("All files", "*.*")])
        if path:
            self.vars[f"paths.{key}"].set(path)

    def _browse_browser(self):
        path = filedialog.askopenfilename(title="Select Brave / Chrome / Edge executable",
                                           filetypes=[("Executable", "*.exe"), ("All files", "*.*")])
        if path:
            self.vars["record.browser_path"].set(path)

    def _browse_output_dir(self):
        path = filedialog.askdirectory(title="Select output directory")
        if path:
            self.vars["recording.output_directory"].set(path)

    def _collect(self) -> dict:
        settings = load_settings()
        for dotted_key, var in self.vars.items():
            section, key = dotted_key.split(".")
            settings[section][key] = var.get()
        return settings

    def _save(self):
        self.settings = self._collect()
        save_settings(self.settings)
        logger.info("Settings saved.")
        messagebox.showinfo("Settings", "Settings saved successfully.")
        self.app.reload_settings()

    def _check_deps(self):
        settings = self._collect()
        report = check_dependencies(settings, force=True)
        if report.all_ok:
            self.dep_status.config(text="All dependencies found.", foreground="#34d399")
        else:
            missing = ", ".join(report.missing())
            self.dep_status.config(text=f"Missing: {missing} - see log console below for install instructions.",
                                    foreground="#f87171")
            for key in report.missing():
                logger.error(report.tools[key].error)
        if not report.browser_path:
            logger.error("No Brave/Chrome/Edge browser found - set 'Browser .exe' above (needed for the RECORD tab).")
        else:
            logger.info("Recorder browser: %s (%s)", report.browser_name, report.browser_path)
