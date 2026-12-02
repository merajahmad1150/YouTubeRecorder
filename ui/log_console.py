"""Scrolling log console shown in the GUI. Polls the shared log queue so
every DEBUG-level line (not just INFO) reaches the screen in real time."""

from __future__ import annotations

import queue
import re
import tkinter as tk
from tkinter import scrolledtext

from utils.logging_setup import get_log_queue

LEVEL_COLORS = {
    "CRITICAL": "#ff5555",
    "ERROR": "#ff5555",
    "WARNING": "#f5c542",
    "INFO": "#8fd6a8",      # ordinary INFO lines are calm green-grey ...
    "DEBUG": "#5f6788",     # ... DEBUG lines are dim
}
# ... and the lines that matter are bright + bold (v2.2: "important sentences highlighted, the rest in a light colour")
IMPORTANT = re.compile(r"(DONE|FAILED|CRASH|VALIDATION|SHOT \d+/|Chosen streams|Chosen \d+|Download \d|Direct download finished|"
                       r"Output file|SIMULATION|Output folder|Video encoder:|written|Scan done|crop=|Screenshot job|record job|"
                       r"RECORD job|Attempt \d|PIN |Wi-Fi|Preview ready|Settings saved|Cancelled)", re.I)


class LogConsole(tk.Frame):
    def __init__(self, parent, height: int = 14):
        super().__init__(parent, bg="#1e1e1e")
        self.text = scrolledtext.ScrolledText(
            self, bg="#1e1e1e", fg="#d4d4d4", insertbackground="#d4d4d4",
            font=("Consolas", 9), wrap="word", state="disabled", height=height,
        )
        self.text.pack(fill="both", expand=True, padx=4, pady=4)
        for level, color in LEVEL_COLORS.items():
            self.text.tag_config(level, foreground=color)
        self.text.tag_config("IMPORTANT", foreground="#5eead4", font=("Consolas", 9, "bold"))
        self.text.tag_config("IMPORTANT_WARN", foreground="#fde047", font=("Consolas", 9, "bold"))
        self.text.tag_config("IMPORTANT_ERR", foreground="#ff7b7b", font=("Consolas", 9, "bold"))

        self.queue = get_log_queue()
        self.after(150, self._poll)

    def _poll(self):
        drained = 0
        try:
            while drained < 200:
                line = self.queue.get_nowait()
                self._append(line)
                drained += 1
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _append(self, line: str):
        tag = None
        for level in LEVEL_COLORS:
            if f"[{level:<7}]"[:9] in line or f"[{level}]" in line:
                tag = level
                break
        if tag in ("ERROR", "CRITICAL"):
            tag = "IMPORTANT_ERR"
        elif tag == "WARNING":
            tag = "IMPORTANT_WARN"
        elif tag in ("INFO", "DEBUG", None) and IMPORTANT.search(line) and tag != "DEBUG":
            tag = "IMPORTANT"
        self.text.configure(state="normal")
        self.text.insert("end", line + "\n", tag or ())
        self.text.see("end")
        self.text.configure(state="disabled")

    def clear(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
