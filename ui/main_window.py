"""Main application window: gradient header, RECORD (default) / legacy cut / live / settings tabs."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import ttk

from core.dependencies import check_dependencies
from ui.archived_tab import ArchivedTab
from ui.live_tab import LiveTab
from ui.log_console import LogConsole
from ui.record_tab import RecordTab
from ui.scrollframe import ScrollFrame
from ui.settings_tab import SettingsTab
from ui.shots_tab import ShotsTab
from ui.theme import C, GradientBar, apply_theme
from ui.widgets import install_input_behaviour, tip
from utils.config import APP_ROOT, load_settings
from utils.logging_setup import get_logger

logger = get_logger()


class App(ttk.Frame):
    def __init__(self, root: tk.Tk, lan_info: dict | None = None):
        super().__init__(root)
        self.root = root
        self.lan_info = lan_info or {}
        self.settings = load_settings()
        self._ui_q: "queue.Queue" = queue.Queue()
        apply_theme(root)
        install_input_behaviour(root)
        self.pack(fill="both", expand=True)
        self._build()
        self.after(100, self._drain)
        self._startup_dependency_check()

    def _build(self):
        sub = "Record any part of a YouTube video at the quality you choose  -  original streams, exact cut, verified"
        if self.lan_info.get("urls"):
            sub += f"   |   Wi-Fi: {self.lan_info['urls'][0]}  PIN {self.lan_info['pin']}"
        try:
            self.logo = tk.PhotoImage(file=str(APP_ROOT / "assets" / "logo_44.png"))
        except Exception as e:
            logger.warning("logo could not be loaded: %s", e)
            self.logo = None
        self.header = GradientBar(self, "YouTube Recorder", sub, logo=self.logo)
        self.header.pack(fill="x")
        self.header.add_gear(self.open_settings, lambda w: tip(w, "Settings: paths, defaults, appearance (hide the log panel), Wi-Fi start-up choice."))

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=(6, 4))
        def page(cls, title):
            sf = ScrollFrame(self.notebook)
            tab = cls(sf.inner, self)
            tab.pack(fill="both", expand=True)
            self.notebook.add(sf, text=title)
            return tab

        self.record_tab = page(RecordTab, "  ●  RECORD  ")
        self.shots_tab = page(ShotsTab, "  📸  SCREENSHOTS  ")
        self.archived_tab = page(ArchivedTab, "  ✂  CUT / DOWNLOAD  ")
        self.live_tab = page(LiveTab, "  ◉  LIVE STREAM  ")
        self.settings_tab = page(SettingsTab, "  ⚙  SETTINGS  ")

        log_frame = ttk.LabelFrame(self, text="Live log - nothing hidden, full detail, timestamped")
        log_frame.pack(fill="both", expand=False, padx=8, pady=(0, 6))
        self.log_frame = log_frame
        self.log_console = LogConsole(log_frame, height=int(self.settings.get("ui", {}).get("log_height", 9)))
        self.log_console.pack(fill="both", expand=True)

        self.status_bar = ttk.Label(self, text="Checking tools in the background...", anchor="w", style="Muted.TLabel")
        self.status_bar.pack(fill="x", side="bottom", padx=10, pady=(0, 4))
        self._apply_log_visibility()

    # ---------------------------------------------------------------- helpers
    def open_settings(self):
        """Gear icon in the header -> SETTINGS tab."""
        for i, tab_id in enumerate(self.notebook.tabs()):
            if "SETTINGS" in self.notebook.tab(tab_id, "text"):
                self.notebook.select(i)
                return

    def _apply_log_visibility(self):
        ui = self.settings.get("ui", {})
        try:
            self.log_console.text.configure(height=int(ui.get("log_height", 9)))
        except Exception:
            pass
        if ui.get("show_log", True):
            if True:
                self.log_frame.pack(fill="both", expand=False, padx=8, pady=(0, 6), before=self.status_bar)
        else:
            self.log_frame.pack_forget()

    def _drain(self):
        try:
            while True:
                self._ui_q.get_nowait()()
        except queue.Empty:
            pass
        self.after(150, self._drain)

    def _startup_dependency_check(self):
        """Runs in a background thread - the window never freezes while tools are probed."""
        logger.info("Running startup dependency check (background)...")

        def work():
            try:
                report = check_dependencies(self.settings, force=True)
            except Exception:
                logger.exception("dependency check crashed")
                return

            def show():
                if report.all_ok and report.browser_path:
                    self.status_bar.configure(text=f"Ready.  Recorder browser: {report.browser_name}", foreground=C["green"])
                else:
                    miss = report.missing() + ([] if report.browser_path else ["browser (Brave/Chrome/Edge)"])
                    self.status_bar.configure(text="Missing: " + ", ".join(miss) + "  -  open SETTINGS to set the paths.",
                                              foreground=C["orange"])
                    for key in report.missing():
                        logger.warning(report.tools[key].error)
                if report.missing_optional():
                    logger.info("Optional tools not found (only the LIVE tab needs them): %s", report.missing_optional())
            self._ui_q.put(show)
        threading.Thread(target=work, name="dep-check", daemon=True).start()

    def get_tool_paths(self) -> dict:
        """Uses the cached report (instant). A full re-check only happens from SETTINGS -> Check Dependencies Now."""
        report = check_dependencies(self.settings)
        return {k: (t.path or "") for k, t in report.tools.items()}

    def reload_settings(self):
        self.settings = load_settings()
        from core.dependencies import invalidate_cache
        invalidate_cache()
        self._apply_log_visibility()
        logger.info("Settings reloaded into running application.")
        self._startup_dependency_check()
