"""
Minimal Chrome DevTools Protocol client (websocket-client, no heavy deps).

Why our own tiny client instead of Playwright/Selenium: we attach to a normal
Brave/Chrome/Edge window that was started by us with a dedicated profile.
Because the browser is NOT launched through an automation framework, there is
no `navigator.webdriver` flag and no automation banner, which keeps YouTube
treating it like an ordinary browser. We only need a handful of CDP calls.
"""

from __future__ import annotations

import itertools
import json
import queue
import threading
from typing import Any, Callable, Optional

import websocket  # websocket-client

from utils.logging_setup import get_logger

logger = get_logger()


class CdpError(RuntimeError):
    pass


class CdpClient:
    def __init__(self, ws_url: str, name: str = "cdp", connect_timeout: float = 15.0):
        self.name = name
        self.ws_url = ws_url
        self._ids = itertools.count(1)
        self._pending: dict[int, dict] = {}
        self._lock = threading.Lock()
        self._handlers: dict[str, list[Callable[[dict], None]]] = {}
        self._events: "queue.Queue[Optional[tuple[str, dict]]]" = queue.Queue()
        self._closed = threading.Event()
        self.ws = websocket.create_connection(
            ws_url, timeout=connect_timeout, suppress_origin=True, enable_multithread=True,
            max_size=None,
        )
        self.ws.settimeout(None)
        self._reader = threading.Thread(target=self._read_loop, name=f"{name}-reader", daemon=True)
        self._dispatcher = threading.Thread(target=self._dispatch_loop, name=f"{name}-events", daemon=True)
        self._reader.start()
        self._dispatcher.start()
        logger.debug("[%s] connected to %s", name, ws_url)

    # ---------------------------------------------------------------- plumbing
    def _read_loop(self):
        try:
            while not self._closed.is_set():
                raw = self.ws.recv()
                if raw is None or raw == "":
                    break
                try:
                    msg = json.loads(raw)
                except Exception:
                    logger.warning("[%s] unparseable message ignored", self.name)
                    continue
                if "id" in msg:
                    with self._lock:
                        slot = self._pending.get(msg["id"])
                    if slot:
                        slot["msg"] = msg
                        slot["event"].set()
                elif "method" in msg:
                    self._events.put((msg["method"], msg.get("params", {})))
        except Exception as e:
            if not self._closed.is_set():
                logger.warning("[%s] websocket reader ended: %s", self.name, e)
        finally:
            self._closed.set()
            with self._lock:
                for slot in self._pending.values():
                    slot["event"].set()
            self._events.put(None)

    def _dispatch_loop(self):
        while True:
            item = self._events.get()
            if item is None:
                return
            method, params = item
            for h in list(self._handlers.get(method, [])):
                try:
                    h(params)
                except Exception:
                    logger.exception("[%s] handler for %s failed", self.name, method)

    # --------------------------------------------------------------------- API
    @property
    def alive(self) -> bool:
        return not self._closed.is_set()

    def on(self, method: str, handler: Callable[[dict], None]) -> None:
        self._handlers.setdefault(method, []).append(handler)

    def send(self, method: str, params: Optional[dict] = None, timeout: float = 30.0) -> dict:
        if self._closed.is_set():
            raise CdpError(f"CDP connection closed (while sending {method})")
        mid = next(self._ids)
        slot = {"event": threading.Event(), "msg": None}
        with self._lock:
            self._pending[mid] = slot
        try:
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        except Exception as e:
            with self._lock:
                self._pending.pop(mid, None)
            raise CdpError(f"send failed for {method}: {e}")
        if not slot["event"].wait(timeout):
            with self._lock:
                self._pending.pop(mid, None)
            raise CdpError(f"timeout after {timeout}s waiting for {method}")
        with self._lock:
            self._pending.pop(mid, None)
        msg = slot["msg"]
        if msg is None:
            raise CdpError(f"connection closed while waiting for {method}")
        if "error" in msg:
            raise CdpError(f"{method}: {msg['error']}")
        return msg.get("result", {})

    def evaluate(self, expression: str, await_promise: bool = False, timeout: float = 30.0) -> Any:
        res = self.send("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": await_promise,
        }, timeout=timeout)
        if "exceptionDetails" in res:
            d = res["exceptionDetails"]
            text = (d.get("exception") or {}).get("description") or d.get("text")
            raise CdpError(f"JS exception: {text}")
        return (res.get("result") or {}).get("value")

    def close(self):
        self._closed.set()
        try:
            self.ws.close()
        except Exception:
            pass
