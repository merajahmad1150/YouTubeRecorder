"""
Frame preview (v2.2): a sample frame of the video with a TIMELINE, frame-by-frame stepping and an optional CROP BOX.

  * Timeline: drag the slider (the picture follows when you let go); Left / Right arrow = ONE frame back / forward,
    Shift+Arrow = 1 second, Ctrl+Arrow = 10 seconds (click the picture or the slider first so it has the keyboard).
  * Crop box: drag inside = move, drag a corner = resize, mouse wheel = bigger/smaller, edges (Free mode) = stretch;
    aspect presets 1:1, 3:4, 4:3, 16:9, 9:16, 3:2, 2:3, 4:5, 5:4, 21:9, Free, or type your own like 7:5.
    The numbers X/Y/W/H are real pixels of the video frame, so what you see is exactly what gets cropped.
  * Only the tiny segment that holds the frame is downloaded (see core/frame_peek.py) - the video is never fetched.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Callable, Optional

from core.frame_peek import FramePeeker
from ui.theme import C, GradientButton
from ui.widgets import tip
from utils import cropbox
from utils.logging_setup import get_logger
from utils.timestamps import format_timestamp_f

logger = get_logger()

VIEW_W = 640          # width of the preview picture on screen (fits a 1366x768 laptop together with the controls)
HANDLE = 7


class FramePreview(tk.Frame):
    def __init__(self, parent, work_dir: Path, show_crop: bool = True, on_time: Optional[Callable[[float], None]] = None,
                 on_set_start: Optional[Callable[[float], None]] = None, on_set_end: Optional[Callable[[float], None]] = None):
        super().__init__(parent, bg=C["bg"])
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.show_crop = show_crop
        self.on_time, self.on_set_start, self.on_set_end = on_time, on_set_start, on_set_end
        self.peeker: Optional[FramePeeker] = None
        self.lo, self.hi = 0.0, 1.0
        self.t = 0.0                      # time of the frame that is on screen
        self.src_w = self.src_h = 0
        self.disp_w = VIEW_W
        self.disp_h = int(VIEW_W * 9 / 16)
        self.photo = None
        self.box: Optional[tuple] = None  # (x, y, w, h) in source pixels
        self.ratio: Optional[float] = None
        self._drag = None
        self._q: "queue.Queue" = queue.Queue()
        self._pend_abs: Optional[float] = None
        self._pend_steps = 0
        self._running = False
        self._lock = threading.Lock()
        self._seq = 0
        self._build()
        self.after(80, self._poll)

    # ------------------------------------------------------------------ layout
    def _build(self):
        self.canvas = tk.Canvas(self, width=self.disp_w, height=self.disp_h, bg="#05050c", highlightthickness=1,
                                highlightbackground=C["line"], takefocus=1)
        self.canvas.grid(row=0, column=0, columnspan=8, sticky="n", pady=(0, 4))
        self._msg = self.canvas.create_text(self.disp_w // 2, self.disp_h // 2, fill=C["muted"], font=("Segoe UI", 11),
                                            text="Press  CHECK VIDEO  and then  LOAD PREVIEW  to see a frame here",
                                            width=self.disp_w - 40, justify="center")
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._on_wheel(e, 120))
        self.canvas.bind("<Button-5>", lambda e: self._on_wheel(e, -120))
        self._bind_keys(self.canvas)

        self.var_t = tk.DoubleVar(value=0.0)
        self.slider = ttk.Scale(self, from_=0, to=1, orient="horizontal", variable=self.var_t, command=self._on_slide)
        self.slider.grid(row=1, column=0, columnspan=8, sticky="we", pady=2)
        self.slider.bind("<ButtonRelease-1>", lambda e: self._go_abs(self.var_t.get()))
        self._bind_keys(self.slider)
        tip(self.slider, "Timeline. Drag, then let go to see that moment. Click it and use the Left/Right arrow keys for single frames.")

        row = ttk.Frame(self)
        row.grid(row=2, column=0, columnspan=8, sticky="we")
        self.time_lbl = ttk.Label(row, text="--:--:--.---", font=("Consolas", 12, "bold"), foreground=C["cyan"])
        self.time_lbl.pack(side="left", padx=(0, 10))
        for txt, frames, hint in (("\u25c0\u25c0 10s", -10, "10 seconds back (Ctrl+Left)"), ("\u25c0 1s", -1, "1 second back (Shift+Left)"),
                                  ("\u25c0 frame", 0, "ONE frame back (Left arrow)"), ("frame \u25b6", 0, "ONE frame forward (Right arrow)"),
                                  ("1s \u25b6", 1, "1 second forward (Shift+Right)"), ("10s \u25b6\u25b6", 10, "10 seconds forward (Ctrl+Right)")):
            if "frame" in txt:
                cmd = (lambda s=(-1 if "\u25c0" in txt else 1): self._go_step(s))
            else:
                cmd = (lambda sec=frames: self._go_seconds(sec))
            b = ttk.Button(row, text=txt, width=9, command=cmd)
            b.pack(side="left", padx=1)
            tip(b, hint)
        self.info_lbl = ttk.Label(row, text="", style="Muted.TLabel")
        self.info_lbl.pack(side="left", padx=10)

        row2 = ttk.Frame(self)
        row2.grid(row=3, column=0, columnspan=8, sticky="we", pady=(4, 0))
        if self.on_set_start:
            b = ttk.Button(row2, text="\u21e5 Use as START", command=lambda: self.on_set_start(self.t))
            b.pack(side="left", padx=(0, 6))
            tip(b, "Copies the time of this exact frame into the START field.")
        if self.on_set_end:
            b = ttk.Button(row2, text="Use as END \u21e4", command=lambda: self.on_set_end(self.t))
            b.pack(side="left", padx=(0, 6))
            tip(b, "Copies the time of this exact frame into the END field.")

        if self.show_crop:
            crop = ttk.LabelFrame(self, text="Crop box")
            crop.grid(row=4, column=0, columnspan=8, sticky="we", pady=(8, 0))
            self.use_crop = tk.BooleanVar(value=False)
            cb = ttk.Checkbutton(crop, text="Crop the screenshots", variable=self.use_crop, command=self._redraw_box)
            cb.grid(row=0, column=0, padx=6, pady=4, sticky="w")
            tip(cb, "Off = full frame, exactly as it is. On = every screenshot is cut with this box (exact source pixels, no resizing).")
            ttk.Label(crop, text="Shape:").grid(row=0, column=1, padx=(14, 2))
            self.ratio_var = tk.StringVar(value="Free")
            self.ratio_cb = ttk.Combobox(crop, textvariable=self.ratio_var, values=list(cropbox.PRESETS), width=9)
            self.ratio_cb.grid(row=0, column=2, padx=2)
            self.ratio_cb.bind("<<ComboboxSelected>>", lambda e: self._apply_ratio())
            self.ratio_cb.bind("<Return>", lambda e: self._apply_ratio())
            tip(self.ratio_cb, "Aspect ratio of the box: pick one or type your own, e.g. 7:5. Original = whole frame, Free = any shape.")
            self.num_vars = {k: tk.StringVar(value="0") for k in "xywh"}
            for i, (k, lab) in enumerate((("x", "X"), ("y", "Y"), ("w", "W"), ("h", "H"))):
                ttk.Label(crop, text=lab).grid(row=0, column=3 + 2 * i, padx=(10, 1))
                e = ttk.Entry(crop, textvariable=self.num_vars[k], width=6)
                e.grid(row=0, column=4 + 2 * i)
                e.bind("<Return>", lambda ev: self._apply_numbers())
                tip(e, f"{lab} of the crop box in real pixels of the video frame. Press Enter to apply.")
            b = ttk.Button(crop, text="Reset", width=7, command=self._reset_box)
            b.grid(row=0, column=11, padx=8)
            tip(b, "Put the box back in the middle of the frame.")
            self.crop_lbl = ttk.Label(crop, text="", style="Muted.TLabel")
            self.crop_lbl.grid(row=1, column=0, columnspan=12, sticky="w", padx=6, pady=(0, 4))
        self.hint = ttk.Label(self, text="Click the picture, then:  \u2190 \u2192 = 1 frame   Shift = 1 s   Ctrl = 10 s   |   crop: drag inside = move, drag a corner = resize, mouse wheel = size",
                              style="Muted.TLabel", wraplength=VIEW_W + 40)
        self.hint.grid(row=5, column=0, columnspan=8, sticky="w", pady=(4, 0))

    def _bind_keys(self, w):
        w.bind("<Left>", lambda e: self._key(-1, e))
        w.bind("<Right>", lambda e: self._key(1, e))
        w.bind("<Up>", lambda e: self._go_seconds(1))
        w.bind("<Down>", lambda e: self._go_seconds(-1))

    def _key(self, sign: int, e):
        if e.state & 0x4:            # Ctrl
            self._go_seconds(10 * sign)
        elif e.state & 0x1:          # Shift
            self._go_seconds(1 * sign)
        else:
            self._go_step(sign)
        return "break"

    # ---------------------------------------------------------------- loading
    def load(self, peeker: FramePeeker, lo: float, hi: float, t0: float):
        """Attach a video. [lo, hi] is the part of the timeline to show; t0 the first frame."""
        self.peeker = peeker
        self.src_w, self.src_h = peeker.width, peeker.height
        self.set_range(lo, hi)
        self.disp_w = VIEW_W
        self.disp_h = max(120, int(round(VIEW_W * (self.src_h or 9) / (self.src_w or 16) / 2)) * 2)
        self.canvas.configure(width=self.disp_w, height=self.disp_h)
        self.canvas.itemconfigure(self._msg, text="Loading preview ...", state="normal")
        self.canvas.coords(self._msg, self.disp_w // 2, self.disp_h // 2)
        self.box = None
        if self.show_crop and self.src_w:
            self._reset_box()
        self._go_abs(t0)

    def set_range(self, lo: float, hi: float):
        if hi <= lo:
            hi = lo + 1.0
        self.lo, self.hi = lo, hi
        self.slider.configure(from_=lo, to=hi)
        self.var_t.set(min(max(self.t, lo), hi))

    # --------------------------------------------------------------- requests
    def current_time(self) -> float:
        return self.t

    def _go_abs(self, t: float):
        if not self.peeker:
            return
        with self._lock:
            self._pend_abs, self._pend_steps = float(t), 0
        self._kick()

    def _go_step(self, frames: int):
        if not self.peeker:
            return
        with self._lock:
            self._pend_steps += frames
        self._kick()

    def _go_seconds(self, sec: float):
        if not self.peeker:
            return
        with self._lock:
            base = self._pend_abs if self._pend_abs is not None else self.t
            self._pend_abs, self._pend_steps = base + sec, 0
        self._kick()

    def _kick(self):
        with self._lock:
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._worker, name="frame-peek", daemon=True).start()

    def _worker(self):
        try:
            while True:
                with self._lock:
                    a, s = self._pend_abs, self._pend_steps
                    self._pend_abs, self._pend_steps = None, 0
                    if a is None and s == 0:
                        self._running = False
                        return
                self._seq += 1
                out = self.work_dir / f"view_{self._seq % 3}.png"
                try:
                    if a is not None:
                        t = max(self.peeker.idx.segments[0].start if self.peeker.idx else 0.0, a)
                        png, tt = self.peeker.frame(t, out, VIEW_W)
                    else:
                        if self.peeker.idx is None:
                            self.peeker.open()
                        png, tt = self.peeker.step(self.t, s, out, VIEW_W)
                    self._q.put(("frame", str(png), tt))
                except Exception as e:
                    logger.exception("preview frame failed")
                    self._q.put(("error", f"{type(e).__name__}: {e}", 0.0))
        except Exception:
            with self._lock:
                self._running = False

    def _poll(self):
        try:
            while True:
                kind, a, b = self._q.get_nowait()
                if kind == "frame":
                    self._show(a, b)
                else:
                    self.info_lbl.configure(text="preview error: " + a[:120], foreground=C["red"])
        except queue.Empty:
            pass
        self.after(80, self._poll)

    def _show(self, png: str, t: float):
        try:
            self.photo = tk.PhotoImage(file=png)
        except tk.TclError as e:
            self.info_lbl.configure(text=f"cannot show frame: {e}", foreground=C["red"])
            return
        self.t = t
        self.disp_w, self.disp_h = self.photo.width(), self.photo.height()
        self.canvas.configure(width=self.disp_w, height=self.disp_h)
        self.canvas.delete("img")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw", tags="img")
        self.canvas.itemconfigure(self._msg, state="hidden")
        self.canvas.tag_lower("img")
        if not self.src_w:
            self.src_w, self.src_h = self.disp_w, self.disp_h
        self.var_t.set(min(max(t, self.lo), self.hi))
        self.time_lbl.configure(text=format_timestamp_f(t))
        self.info_lbl.configure(text=f"{self.src_w}x{self.src_h}  {self.peeker.fps:g} fps", foreground=C["muted"])
        if self.show_crop:
            if self.box is None:
                self._reset_box()
            self._redraw_box()
        if self.on_time:
            self.on_time(t)

    def _on_slide(self, _v):
        self.time_lbl.configure(text=format_timestamp_f(self.var_t.get()))

    # -------------------------------------------------------------- crop box
    @property
    def scale(self) -> float:
        return self.disp_w / float(self.src_w or self.disp_w or 1)

    def _reset_box(self):
        if not self.src_w:
            return
        self.box = cropbox.fit_ratio(self.src_w, self.src_h, self.ratio if (self.ratio or 0) > 0 else (None if self.ratio is None else -1.0))
        self._redraw_box()

    def _apply_ratio(self):
        txt = self.ratio_var.get().strip()
        try:
            r = cropbox.PRESETS[txt] if txt in cropbox.PRESETS else cropbox.parse_ratio(txt)
        except (ValueError, ZeroDivisionError):
            self.crop_lbl.configure(text=f"'{txt}' is not a ratio - use e.g. 16:9", foreground=C["red"])
            return
        self.ratio = r
        if not self.src_w:
            return
        if r is not None and r < 0:
            self.box = (0, 0, self.src_w, self.src_h)
        elif self.box is None:
            self.box = cropbox.fit_ratio(self.src_w, self.src_h, r)
        else:
            self.box = cropbox.enforce_ratio(self.box, self.src_w, self.src_h, r)
        self.use_crop.set(True if (r is None or r >= 0) else self.use_crop.get())
        self._redraw_box()

    def _apply_numbers(self):
        try:
            vals = [int(float(self.num_vars[k].get())) for k in "xywh"]
        except ValueError:
            return
        x, y, w, h = vals
        if self.ratio and self.ratio > 0:
            h = int(round(w / self.ratio))
        self.box = cropbox.clamp((x, y, max(cropbox.MIN_SIZE, w), max(cropbox.MIN_SIZE, h)), self.src_w, self.src_h)
        self._redraw_box()

    def get_crop(self) -> Optional[tuple]:
        """(x, y, w, h) in source pixels, or None when cropping is off / the box is the whole frame."""
        if not self.show_crop or not self.use_crop.get() or not self.box or not self.src_w:
            return None
        if tuple(self.box) == (0, 0, self.src_w, self.src_h):
            return None
        return tuple(int(v) for v in self.box)

    def _redraw_box(self):
        if not self.show_crop:
            return
        self.canvas.delete("crop")
        if not self.box or not self.src_w:
            return
        x, y, w, h = self.box
        for k, v in zip("xywh", self.box):
            self.num_vars[k].set(str(int(v)))
        active = self.use_crop.get()
        s = self.scale
        x0, y0, x1, y1 = x * s, y * s, (x + w) * s, (y + h) * s
        if active:
            for r in ((0, 0, self.disp_w, y0), (0, y1, self.disp_w, self.disp_h), (0, y0, x0, y1), (x1, y0, self.disp_w, y1)):
                self.canvas.create_rectangle(*r, fill="#000000", stipple="gray50", outline="", tags="crop")
            for f in (1 / 3, 2 / 3):                              # rule-of-thirds guides
                self.canvas.create_line(x0 + (x1 - x0) * f, y0, x0 + (x1 - x0) * f, y1, fill="#ffffff", stipple="gray25", tags="crop")
                self.canvas.create_line(x0, y0 + (y1 - y0) * f, x1, y0 + (y1 - y0) * f, fill="#ffffff", stipple="gray25", tags="crop")
        col = C["cyan"] if active else C["muted"]
        self.canvas.create_rectangle(x0, y0, x1, y1, outline=col, width=2, dash=() if active else (4, 3), tags="crop")
        for cx, cy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
            self.canvas.create_rectangle(cx - HANDLE, cy - HANDLE, cx + HANDLE, cy + HANDLE, fill=C["violet"] if active else C["panel2"],
                                         outline="#ffffff", tags="crop")
        if hasattr(self, "crop_lbl"):
            g = _gcd(int(w), int(h))
            self.crop_lbl.configure(text=(f"Crop {int(w)}x{int(h)} px  (ratio {int(w) // g}:{int(h) // g})" if active else "Crop is OFF - screenshots keep the full frame"),
                                    foreground=C["muted"])

    def _hit(self, ex, ey):
        if not self.box:
            return None
        x, y, w, h = self.box
        s = self.scale
        x0, y0, x1, y1 = x * s, y * s, (x + w) * s, (y + h) * s
        for name, (cx, cy) in (("nw", (x0, y0)), ("ne", (x1, y0)), ("sw", (x0, y1)), ("se", (x1, y1))):
            if abs(ex - cx) <= HANDLE + 4 and abs(ey - cy) <= HANDLE + 4:
                return ("corner", name)
        if self.ratio is None:
            if abs(ex - x0) <= 4 and y0 < ey < y1:
                return ("edge", "w")
            if abs(ex - x1) <= 4 and y0 < ey < y1:
                return ("edge", "e")
            if abs(ey - y0) <= 4 and x0 < ex < x1:
                return ("edge", "n")
            if abs(ey - y1) <= 4 and x0 < ex < x1:
                return ("edge", "s")
        if x0 < ex < x1 and y0 < ey < y1:
            return ("move", "")
        return None

    def _on_press(self, e):
        self.canvas.focus_set()
        if not self.show_crop or not self.src_w:
            return
        if not self.use_crop.get():
            return
        hit = self._hit(e.x, e.y)
        if hit is None:                       # start a brand-new box where the user clicks
            px, py = e.x / self.scale, e.y / self.scale
            self.box = (px, py, cropbox.MIN_SIZE, cropbox.MIN_SIZE)
            hit = ("corner", "se")
            self.box = cropbox.clamp(self.box, self.src_w, self.src_h)
        self._drag = {"hit": hit, "x": e.x, "y": e.y, "box": self.box}

    def _on_drag(self, e):
        d = self._drag
        if not d or not self.box:
            return
        s = self.scale
        kind, name = d["hit"]
        if kind == "move":
            self.box = cropbox.move(d["box"], (e.x - d["x"]) / s, (e.y - d["y"]) / s, self.src_w, self.src_h)
        elif kind == "corner":
            self.box = cropbox.resize_corner(d["box"], name, e.x / s, e.y / s, self.src_w, self.src_h, self.ratio)
        else:
            self.box = cropbox.resize_edge(d["box"], name, e.x / s, e.y / s, self.src_w, self.src_h)
        self._redraw_box()

    def _on_hover(self, e):
        if not self.show_crop or not self.use_crop.get():
            self.canvas.configure(cursor="arrow")
            return
        hit = self._hit(e.x, e.y)
        cur = "arrow"
        if hit:
            k, n = hit
            cur = {"move": "fleur", "corner": {"nw": "top_left_corner", "se": "bottom_right_corner", "ne": "top_right_corner",
                                              "sw": "bottom_left_corner"}.get(n, "sizing"),
                   "edge": "sb_h_double_arrow" if n in "ns" else "sb_h_double_arrow"}[k]
            if k == "edge":
                cur = "sb_v_double_arrow" if n in "ns" else "sb_h_double_arrow"
        self.canvas.configure(cursor=cur)

    def _on_wheel(self, e, delta=None):
        if not self.show_crop or not self.box or not self.use_crop.get():
            return
        d = delta if delta is not None else e.delta
        self.box = cropbox.scale(self.box, 1.06 if d > 0 else 1 / 1.06, self.src_w, self.src_h, self.ratio)
        self._redraw_box()


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return max(1, a)


class PickerWindow(tk.Toplevel):
    """Opened from the RECORD tab: find the exact first / last frame of the part you want and copy the times back."""

    def __init__(self, app, peeker: FramePeeker, lo: float, hi: float, t0: float, on_start: Callable[[float], None],
                 on_end: Callable[[float], None], work_dir: Path):
        super().__init__(app.root)
        self.title("Pick the exact first and last frame")
        self.configure(bg=C["bg"])
        self.transient(app.root)
        self.prev = FramePreview(self, work_dir, show_crop=False, on_set_start=on_start, on_set_end=on_end)
        self.prev.pack(padx=12, pady=12)
        self.prev.load(peeker, lo, hi, t0)
        self.bind("<Escape>", lambda e: self.destroy())
