"""
Colourful gradient look for the whole app (Tk has no native gradients, so
headers and buttons are drawn on canvases; the rest is a dark ttk theme).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

C = {
    "bg": "#10101c", "panel": "#181830", "panel2": "#212145", "field": "#0c0c18", "text": "#eef0ff",
    "muted": "#9aa3d0", "violet": "#8b5cf6", "cyan": "#22d3ee", "green": "#34d399", "orange": "#fb923c",
    "pink": "#f472b6", "red": "#f87171", "yellow": "#fbbf24", "blue": "#60a5fa", "line": "#34346a",
}

FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI", 10, "bold")
FONT_H = ("Segoe UI", 18, "bold")
MONO = ("Consolas", 9)


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def lerp(c1: str, c2: str, t: float) -> str:
    a, b = _rgb(c1), _rgb(c2)
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def lighten(c: str, t: float = 0.18) -> str:
    return lerp(c, "#ffffff", t)


def apply_theme(root: tk.Tk) -> None:
    root.configure(bg=C["bg"])
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except tk.TclError:
        pass
    st.configure(".", background=C["bg"], foreground=C["text"], fieldbackground=C["field"], font=FONT,
                 bordercolor=C["line"], lightcolor=C["panel"], darkcolor=C["panel"], troughcolor=C["field"])
    st.configure("TFrame", background=C["bg"])
    st.configure("Card.TFrame", background=C["panel"])
    st.configure("TLabel", background=C["bg"], foreground=C["text"])
    st.configure("Card.TLabel", background=C["panel"], foreground=C["text"])
    st.configure("Muted.TLabel", background=C["bg"], foreground=C["muted"])
    st.configure("TLabelframe", background=C["bg"], bordercolor=C["line"], relief="solid")
    st.configure("TLabelframe.Label", background=C["bg"], foreground=C["cyan"], font=FONT_B)
    st.configure("TEntry", fieldbackground=C["field"], foreground=C["text"], insertcolor=C["cyan"], padding=5)
    st.map("TEntry", bordercolor=[("focus", C["violet"])], fieldbackground=[("readonly", C["panel2"])])
    st.configure("TCombobox", fieldbackground=C["field"], background=C["panel2"], foreground=C["text"],
                 arrowcolor=C["cyan"], padding=4)
    st.map("TCombobox", fieldbackground=[("readonly", C["field"])], foreground=[("readonly", C["text"])],
           bordercolor=[("focus", C["violet"])])
    root.option_add("*TCombobox*Listbox.background", C["field"])
    root.option_add("*TCombobox*Listbox.foreground", C["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["violet"])
    root.option_add("*TCombobox*Listbox.font", FONT)
    st.map("TCombobox",
           fieldbackground=[("readonly", "focus", C["panel2"]), ("readonly", C["field"]), ("disabled", C["panel"])],
           foreground=[("disabled", C["muted"]), ("readonly", "focus", "#ffffff"), ("readonly", C["text"])],
           selectbackground=[("readonly", "focus", C["panel2"]), ("readonly", C["field"]), ("!readonly", C["violet"])],
           selectforeground=[("readonly", "focus", "#ffffff"), ("readonly", C["text"]), ("!readonly", "#ffffff")],
           bordercolor=[("focus", C["violet"])], arrowcolor=[("disabled", C["muted"]), ("active", "#ffffff")])
    st.configure("TCombobox", selectbackground=C["violet"], selectforeground="#ffffff", arrowsize=15)
    st.configure("TEntry", selectbackground=C["violet"], selectforeground="#ffffff")
    st.map("TEntry", foreground=[("disabled", C["muted"]), ("readonly", C["text"])],
           selectbackground=[("focus", C["violet"])], selectforeground=[("focus", "#ffffff")])
    # the up/down arrows of Spinbox were drawn dark-on-dark (invisible) in the first theme
    st.configure("TSpinbox", fieldbackground=C["field"], background=C["panel2"], foreground=C["text"],
                 arrowcolor=C["cyan"], bordercolor=C["line"], lightcolor=C["panel2"], darkcolor=C["panel2"],
                 insertcolor=C["cyan"], selectbackground=C["violet"], selectforeground="#ffffff", padding=5, arrowsize=15)
    st.map("TSpinbox", arrowcolor=[("pressed", "#ffffff"), ("active", "#ffffff"), ("disabled", C["muted"])],
           background=[("active", C["violet"]), ("pressed", C["blue"])], bordercolor=[("focus", C["violet"])],
           foreground=[("disabled", C["muted"])])
    st.configure("TCheckbutton", background=C["bg"], foreground=C["text"])
    st.map("TCheckbutton", background=[("active", C["bg"])], indicatorcolor=[("selected", C["green"])])
    st.configure("TRadiobutton", background=C["bg"], foreground=C["text"])
    st.configure("TButton", background=C["panel2"], foreground=C["text"], padding=(10, 5), bordercolor=C["line"])
    st.map("TButton", background=[("active", C["violet"]), ("pressed", C["blue"])])
    st.configure("TNotebook", background=C["bg"], bordercolor=C["line"], tabmargins=(4, 4, 4, 0))
    st.configure("TNotebook.Tab", background=C["panel"], foreground=C["muted"], padding=(18, 8), font=FONT_B)
    st.map("TNotebook.Tab", background=[("selected", C["violet"]), ("active", C["panel2"])],
           foreground=[("selected", "#ffffff")])
    st.configure("Horizontal.TProgressbar", troughcolor=C["field"], background=C["green"], bordercolor=C["line"],
                 lightcolor=C["cyan"], darkcolor=C["green"], thickness=16)
    st.configure("TScrollbar", background=C["panel2"], troughcolor=C["field"], arrowcolor=C["cyan"])
    st.configure("TSeparator", background=C["line"])


def style_text(widget: tk.Text) -> None:
    widget.configure(bg=C["field"], fg=C["text"], insertbackground=C["cyan"], selectbackground=C["violet"],
                     selectforeground="#ffffff", relief="flat", highlightthickness=1, highlightbackground=C["line"],
                     highlightcolor=C["violet"], font=MONO)


class GradientBar(tk.Canvas):
    """Header strip with a horizontal multi-colour gradient, a title and a subtitle."""

    def __init__(self, parent, title: str, subtitle: str = "", colors=("#6d28d9", "#2563eb", "#06b6d4"), height=74,
                 logo: "tk.PhotoImage | None" = None):
        super().__init__(parent, height=height, highlightthickness=0, bd=0, bg=C["bg"])
        self.title, self.subtitle, self.colors, self.logo = title, subtitle, colors, logo
        self.bind("<Configure>", lambda e: self._draw())

    def add_gear(self, command, tooltip_cb=None) -> tk.Label:
        """Settings gear in the top-right corner."""
        gear = tk.Label(self, text="\u2699", font=("Segoe UI Symbol", 22), fg="#ffffff", bg=self.colors[-1], cursor="hand2", bd=0, padx=6)
        gear.place(relx=1.0, x=-14, rely=0.5, anchor="e")
        gear.bind("<Button-1>", lambda e: command())
        gear.bind("<Enter>", lambda e: gear.configure(fg="#fde68a"))
        gear.bind("<Leave>", lambda e: gear.configure(fg="#ffffff"))
        if tooltip_cb:
            tooltip_cb(gear)
        self.gear = gear
        return gear

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4:
            return
        n = len(self.colors) - 1
        steps = max(2, w // 3)
        for i in range(steps):
            t = i / (steps - 1) * n
            idx = min(int(t), n - 1)
            col = lerp(self.colors[idx], self.colors[idx + 1], t - idx)
            x0 = int(i * w / steps)
            self.create_rectangle(x0, 0, int((i + 1) * w / steps) + 1, h, fill=col, outline=col)
        x0 = 22
        if self.logo is not None:
            self.create_image(14, h // 2, image=self.logo, anchor="w")
            x0 = 14 + self.logo.width() + 12
        self.create_text(x0, h // 2 - (10 if self.subtitle else 0), text=self.title, anchor="w", fill="#ffffff",
                         font=FONT_H)
        if self.subtitle:
            self.create_text(x0 + 2, h // 2 + 17, text=self.subtitle, anchor="w", fill="#e6e9ff", font=("Segoe UI", 9))


class GradientButton(tk.Canvas):
    """Rounded-looking gradient button with hover/disabled states and keyboard activation."""

    def __init__(self, parent, text: str, command=None, colors=("#8b5cf6", "#22d3ee"), width=190, height=38,
                 font=FONT_B):
        super().__init__(parent, width=width, height=height, highlightthickness=0, bd=0, bg=C["bg"], cursor="hand2",
                         takefocus=1)
        self.text, self.command, self.colors, self.font = text, command, colors, font
        self._hover = False
        self._enabled = True
        self._bw, self._bh = width, height
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<Button-1>", self._click)
        self.bind("<Return>", self._click)
        self.bind("<space>", self._click)
        self.bind("<FocusIn>", lambda e: self._draw())
        self.bind("<FocusOut>", lambda e: self._draw())
        self._draw()

    def _set_hover(self, v: bool):
        self._hover = v
        self._draw()

    def _click(self, _e=None):
        if self._enabled and self.command:
            self.command()

    def set_text(self, text: str):
        self.text = text
        self._draw()

    def set_enabled(self, on: bool):
        self._enabled = on
        self.configure(cursor="hand2" if on else "arrow")
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self._bw, self._bh
        c1, c2 = self.colors
        if not self._enabled:
            c1, c2 = "#3a3a55", "#2c2c44"
        elif self._hover:
            c1, c2 = lighten(c1), lighten(c2)
        for x in range(w):
            col = lerp(c1, c2, x / max(1, w - 1))
            self.create_line(x, 0, x, h, fill=col)
        outline = "#ffffff" if self.focus_get() is self else lerp(c1, "#000000", 0.35)
        self.create_rectangle(0, 0, w - 1, h - 1, outline=outline)
        self.create_text(w // 2, h // 2, text=self.text, fill="#ffffff" if self._enabled else "#8a8aa8", font=self.font)


def section_title(parent, icon: str, text: str, color: str) -> tk.Frame:
    f = tk.Frame(parent, bg=C["bg"])
    tk.Label(f, text=icon, fg=color, bg=C["bg"], font=("Segoe UI Symbol", 13, "bold")).pack(side="left")
    tk.Label(f, text=" " + text, fg=C["text"], bg=C["bg"], font=FONT_B).pack(side="left")
    return f
