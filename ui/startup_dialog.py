"""Small start-up window: GUI only on this PC, or GUI + a Wi-Fi web page for phone/tablet."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ui.theme import C, FONT, GradientBar, GradientButton, apply_theme


def ask_run_mode(root: tk.Tk, default: str = "gui") -> tuple[str, bool]:
    """Returns (mode, remember). mode is 'gui' or 'lan'."""
    apply_theme(root)
    result = {"mode": default, "remember": False}
    win = tk.Toplevel(root)
    win.title("How do you want to run it?")
    win.configure(bg=C["bg"])
    win.resizable(False, False)

    # NOTE: win.transient(root) was removed on purpose. main.py withdraws the root
    # window before calling this dialog, and on Windows a transient child of a
    # withdrawn parent is never shown - the app then waits forever for an
    # answer from a window nobody can see.

    # Centre the dialog on the screen.
    w, h = 560, 330
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{w}x{h}+{max((sw - w) // 2, 0)}+{max((sh - h) // 3, 0)}")

    GradientBar(win, "Start mode", "Choose how to use the recorder this time", height=70).pack(fill="x")
    body = tk.Frame(win, bg=C["bg"])
    body.pack(fill="both", expand=True, padx=22, pady=14)
    tk.Label(body, text="Both options keep ALL work on this PC; the Wi-Fi option only adds a remote control page.",
             bg=C["bg"], fg=C["muted"], font=FONT, wraplength=500, justify="left").pack(anchor="w", pady=(0, 10))
    remember = tk.BooleanVar(value=False)

    def pick(mode):
        result["mode"] = mode
        result["remember"] = remember.get()
        win.destroy()

    GradientButton(body, "🖥  GUI only (this computer)", lambda: pick("gui"), colors=("#2563eb", "#06b6d4"), width=500, height=46).pack(pady=5)
    GradientButton(body, "📶  GUI + also open on phone/tablet (same Wi-Fi)", lambda: pick("lan"), colors=("#8b5cf6", "#ec4899"), width=500, height=46).pack(pady=5)
    ttk.Checkbutton(body, text="Remember my choice (change later in config/settings.json -> startup)", variable=remember).pack(anchor="w", pady=10)
    win.protocol("WM_DELETE_WINDOW", lambda: pick(default))

    # Force the dialog to actually appear, in front of everything else.
    win.update_idletasks()
    win.deiconify()
    win.lift()
    win.attributes("-topmost", True)
    win.focus_force()
    # Drop "always on top" shortly after so it doesn't stay above other apps.
    win.after(400, lambda: win.winfo_exists() and win.attributes("-topmost", False))

    # grab_set() fails if the window isn't visible yet, so wait for it first.
    try:
        win.wait_visibility()
        win.grab_set()
    except tk.TclError:
        pass  # a missing grab is harmless; the dialog still works

    root.wait_window(win)
    return result["mode"], result["remember"]
