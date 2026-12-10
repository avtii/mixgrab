"""Single key presses from the terminal while the downloads run (T switches the throttle)."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from typing import Callable

log = logging.getLogger("mixgrab")


class Keys:
    """Reads keys in a background thread and hands each to on_key(ch) on the event loop.
    Does nothing when stdin isn't a terminal (piped, or run from a script)."""

    def __init__(self, on_key: Callable[[str], None]):
        self.on_key = on_key
        self.ok = sys.stdin is not None and sys.stdin.isatty()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._restore = None

    def __enter__(self):
        if not self.ok:
            return self
        loop = asyncio.get_running_loop()
        deliver = lambda ch: loop.call_soon_threadsafe(self.on_key, ch)
        try:
            read = self._windows() if os.name == "nt" else self._posix()
        except Exception:
            log.debug("no key input", exc_info=True)
            self.ok = False
            return self

        def loop_keys():
            while not self._stop.is_set():
                try:
                    ch = read()
                except Exception:
                    log.debug("key read failed", exc_info=True)
                    return
                if ch:
                    deliver(ch)
        self._thread = threading.Thread(target=loop_keys, name="mixgrab-keys", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        if self._restore:
            self._restore()

    def _windows(self):
        import msvcrt

        def read() -> str:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):      # arrow / function keys come as two codes
                    msvcrt.getwch()
                    return ""
                return ch
            self._stop.wait(0.1)
            return ""
        return read

    def _posix(self):
        import select
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        tty.setcbreak(fd)                      # keys arrive one by one, unechoed; Ctrl+C still works
        self._restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, old)

        def read() -> str:
            r, _, _ = select.select([fd], [], [], 0.1)
            return os.read(fd, 1).decode(errors="ignore") if r else ""
        return read
