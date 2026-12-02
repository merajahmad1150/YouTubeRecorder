"""
YouTube Recorder - entry point.

Startup is deliberately defensive: if anything goes wrong before or while the
GUI is up, a message box is shown (not just a vanished window) and the full
traceback is written to logs\\ with a timestamp, so a crash can always be
diagnosed afterwards. Ctrl+C in the terminal closes everything cleanly
(and kills any recorder browser) instead of being logged as a crash.
"""

from __future__ import annotations

import atexit
import sys
import threading
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from utils.logging_setup import setup_logging  # noqa: E402


def _cleanup(logger):
    try:
        from core.browser_session import stop_all_sessions
        stop_all_sessions()
    except Exception:
        logger.exception("cleanup failed")


def main():
    logger, log_path = setup_logging(session_name="gui")
    logger.info("=" * 70)
    logger.info("YouTube Recorder starting up")
    logger.info("Python: %s", sys.version)
    logger.info("Log file for this session: %s", log_path)
    logger.info("=" * 70)
    atexit.register(_cleanup, logger)

    try:
        import tkinter as tk
        from ui.main_window import App
        from ui.startup_dialog import ask_run_mode
        from utils.config import load_settings, save_settings
    except Exception:
        logger.critical("Failed to import GUI modules:\n%s", traceback.format_exc())
        _show_fatal_error_box("Failed to start", traceback.format_exc(), log_path)
        return 1

    try:
        try:
            from tkinterdnd2 import TkinterDnD
            root = TkinterDnD.Tk()
            logger.info("Drag-and-drop is available (tkinterdnd2): drop a link on the link boxes.")
        except Exception as dnd_err:
            root = tk.Tk()
            logger.info("Drag-and-drop is not available (%s) - optional: uv pip install tkinterdnd2", dnd_err)
        root.title("YouTube Recorder")
        try:
            from utils.config import APP_ROOT
            holder_icon = tk.PhotoImage(file=str(APP_ROOT / "assets" / "logo_96.png"))
            root.iconphoto(True, holder_icon)
            root._icon_ref = holder_icon
            if sys.platform.startswith("win"):
                root.iconbitmap(str(APP_ROOT / "assets" / "logo.ico"))
        except Exception as icon_err:
            logger.warning("Window icon could not be set: %s", icon_err)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(1040, sw - 30), min(900, sh - 80)      # the laptop screen is 1366x768: never taller than the screen
        root.geometry(f"{w}x{h}+{max((sw - w) // 2, 0)}+8")
        root.minsize(min(860, sw - 30), min(520, sh - 80))
        logger.info("Screen %dx%d -> window %dx%d", sw, sh, w, h)
        settings = load_settings()
        st = settings.get("startup", {})
        mode = st.get("default_mode", "gui")
        root.withdraw()
        if st.get("ask_mode", True):
            logger.info("Showing the start-mode window (choose GUI only or GUI + Wi-Fi)...")
            try:
                mode, remember = ask_run_mode(root, mode)
            except Exception:
                logger.exception("Start-mode window failed - continuing with '%s'", mode)
                remember = False
            if remember:
                settings["startup"].update(ask_mode=False, default_mode=mode)
                save_settings(settings)
                logger.info("Start mode remembered: %s", mode)
        root.deiconify()
        logger.info("Start mode: %s", "GUI + Wi-Fi web page" if mode == "lan" else "GUI only")

        lan_info = None
        holder = {}
        if mode == "lan":
            try:
                from web.server import WebController, start_web
                holder["ctl"] = WebController(lambda: holder["app"].get_tool_paths())
                lan_info = start_web(holder["ctl"], int(st.get("lan_port", 8765)))
            except Exception:
                logger.exception("Could not start the Wi-Fi web page - continuing GUI only")
        app = App(root, lan_info)
        holder["app"] = app

        quit_flag = threading.Event()

        def real_close():
            logger.info("Application closing.")
            _cleanup(logger)
            root.destroy()

        def on_close():
            logger.info("Window close requested by user.")
            if lan_info and not quit_flag.is_set():
                from tkinter import messagebox
                ans = messagebox.askyesnocancel(
                    "Keep the Wi-Fi page running?",
                    "The Wi-Fi page is switched on.\n\nYES  = hide this window but keep everything running, so you can keep using it from your phone "
                    "(the black console window stays open; use the 'Quit app on PC' button on the page, or close the console, to stop it).\n"
                    "NO  = close the whole program.\nCANCEL  = stay.")
                if ans is None:
                    return
                if ans:
                    root.withdraw()
                    logger.warning("Window hidden - the Wi-Fi page keeps running at %s (PIN %s). Stop it from the page ('Quit app on PC') "
                                   "or by closing the console window.", lan_info["urls"][0], lan_info["pin"])
                    return
            real_close()

        if "ctl" in holder:
            holder["ctl"].on_quit = quit_flag.set

        def poll_quit():
            if quit_flag.is_set():
                logger.warning("Quit requested from the Wi-Fi page.")
                real_close()
                return
            root.after(500, poll_quit)
        root.after(500, poll_quit)

        root.protocol("WM_DELETE_WINDOW", on_close)
        logger.info("GUI initialized. Entering main loop.")
        try:
            root.mainloop()
        except KeyboardInterrupt:
            logger.info("Ctrl+C received in the terminal - shutting down cleanly.")
            _cleanup(logger)
            try:
                root.destroy()
            except Exception:
                pass
        logger.info("Application exited normally.")
        return 0
    except KeyboardInterrupt:
        logger.info("Interrupted from the terminal (Ctrl+C) - exiting.")
        _cleanup(logger)
        return 0
    except Exception:
        tb = traceback.format_exc()
        logger.critical("FATAL ERROR - application crashed:\n%s", tb)
        _show_fatal_error_box("Application crashed", tb, log_path)
        return 1


def _show_fatal_error_box(title: str, details: str, log_path: Path | None = None):
    """Last-resort error display so the app never just silently disappears."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        msg = details[-1500:]
        if log_path:
            msg += f"\n\nFull details were written to:\n{log_path}"
        messagebox.showerror(title, msg)
        root.destroy()
    except Exception:
        print(f"FATAL: {title}\n{details}", file=sys.stderr)
        input("Press Enter to close...")


if __name__ == "__main__":
    sys.exit(main())
