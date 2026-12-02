"""
Keyboard + mouse behaviour shared by every text field in the app:
  * right-click menu: Cut / Copy / Paste / Select all (paste goes to the click
    position and only replaces text if some text was selected first);
  * Ctrl+A/C/X/V work everywhere; Enter moves to the next field;
  * Ctrl+Enter = primary action, Esc = cancel, F5 = check (virtual events).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ui.theme import C, FONT

_CLASSES = ("Entry", "TEntry", "TCombobox", "Text", "Spinbox", "TSpinbox")


def _is_text(w) -> bool:
    return isinstance(w, tk.Text)


def _state(w) -> str:
    try:
        return str(w.cget("state"))
    except Exception:
        return "normal"


def _has_selection(w) -> bool:
    try:
        if _is_text(w):
            return bool(w.tag_ranges("sel"))
        return bool(w.selection_present())
    except Exception:
        return False


def _select_all(w):
    if _is_text(w):
        w.tag_add("sel", "1.0", "end-1c")
        w.mark_set("insert", "end-1c")
    else:
        w.selection_range(0, "end")
        w.icursor("end")
    return "break"


def _show_menu(event):
    w = event.widget
    st = _state(w)
    editable = st == "normal"
    w.focus_set()
    if not _has_selection(w) and editable:
        try:  # right-click puts the cursor where you clicked, so paste goes THERE
            if _is_text(w):
                w.mark_set("insert", f"@{event.x},{event.y}")
            else:
                w.icursor(f"@{event.x}")
        except Exception:
            pass
    menu = tk.Menu(w, tearoff=0, bg=C["panel2"], fg=C["text"], activebackground=C["violet"],
                   activeforeground="#ffffff", font=FONT, bd=0)
    sel = _has_selection(w)
    menu.add_command(label="Cut      Ctrl+X", state="normal" if (editable and sel) else "disabled",
                     command=lambda: w.event_generate("<<Cut>>"))
    menu.add_command(label="Copy     Ctrl+C", state="normal" if sel else "disabled",
                     command=lambda: w.event_generate("<<Copy>>"))
    menu.add_command(label="Paste    Ctrl+V", state="normal" if editable else "disabled",
                     command=lambda: w.event_generate("<<Paste>>"))
    menu.add_separator()
    menu.add_command(label="Select all   Ctrl+A", command=lambda: _select_all(w))
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return "break"


def _enter_next(event):
    w = event.widget
    if _is_text(w):
        return None
    nxt = w.tk_focusNext()
    if nxt is not None:
        nxt.focus_set()
        try:
            if isinstance(nxt, (tk.Entry, ttk.Entry)):
                nxt.selection_range(0, "end")
        except Exception:
            pass
    return "break"


def install_input_behaviour(root: tk.Tk) -> None:
    for cls in _CLASSES:
        root.bind_class(cls, "<Button-3>", _show_menu, add="+")
        root.bind_class(cls, "<Control-a>", lambda e: _select_all(e.widget), add="+")
        root.bind_class(cls, "<Control-A>", lambda e: _select_all(e.widget), add="+")
        if cls != "Text":
            root.bind_class(cls, "<Return>", _enter_next, add="+")
    # Windows Tk already maps Ctrl+C/X/V to <<Copy>>/<<Cut>>/<<Paste>>; make Shift+Insert / Ctrl+Insert work too
    for cls in _CLASSES:
        root.bind_class(cls, "<Shift-Insert>", lambda e: e.widget.event_generate("<<Paste>>"), add="+")
        root.bind_class(cls, "<Control-Insert>", lambda e: e.widget.event_generate("<<Copy>>"), add="+")
    root.bind_all("<Control-Return>", lambda e: root.event_generate("<<PrimaryAction>>"))
    root.bind_all("<Escape>", lambda e: root.event_generate("<<CancelAction>>"))
    root.bind_all("<F5>", lambda e: root.event_generate("<<CheckAction>>"))


# ----------------------------------------------------------------------------- tooltips (v2.2)
class Tooltip:
    """Small explanation box that appears when the mouse rests on a widget (any widget, incl. canvases)."""

    def __init__(self, widget, text: str, delay: int = 450, wrap: int = 380):
        self.widget, self.text, self.delay, self.wrap = widget, text, delay, wrap
        self._tip = None
        self._job = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self._job = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def _show(self):
        if self._tip is not None or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 14
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            self._tip = tk.Toplevel(self.widget)
            self._tip.wm_overrideredirect(True)
            self._tip.attributes("-topmost", True)
            tk.Label(self._tip, text=self.text, justify="left", wraplength=self.wrap, bg="#262650", fg="#eef0ff",
                     relief="solid", bd=1, padx=8, pady=5, font=("Segoe UI", 9)).pack()
            self._tip.update_idletasks()
            sw, sh = self._tip.winfo_screenwidth(), self._tip.winfo_screenheight()
            w, h = self._tip.winfo_reqwidth(), self._tip.winfo_reqheight()
            if x + w > sw - 8:
                x = max(8, sw - w - 8)
            if y + h > sh - 8:
                y = max(8, self.widget.winfo_rooty() - h - 6)
            self._tip.wm_geometry(f"+{x}+{y}")
        except Exception:
            self._tip = None

    def _hide(self, _e=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None


def tip(widget, text: str):
    """Shortcut: tip(widget, "what this does")."""
    try:
        Tooltip(widget, text)
    except Exception:
        pass
    return widget


# ------------------------------------------------------------------ drag & drop (optional)
def enable_text_drop(widget, on_text, logger=None) -> bool:
    """Drop a link (or a file) onto `widget`. Needs the optional 'tkinterdnd2' package; without it nothing changes."""
    try:
        widget.drop_target_register("DND_Text", "DND_Files")

        def _drop(event):
            data = (event.data or "").strip()
            if data.startswith("{") and data.endswith("}"):
                data = data[1:-1]
            on_text(data.splitlines()[0].strip() if data else "")
            return event.action
        widget.dnd_bind("<<Drop>>", _drop)
        return True
    except Exception as e:           # tkinterdnd2 not installed / root is a plain Tk
        if logger:
            logger.debug("drag-and-drop not available on %s: %s", widget, e)
        return False
