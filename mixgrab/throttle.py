"""Go easy on the home connection: a cap on download speed and on how many tracks download at once, so
mixgrab doesn't swamp the router (video calls, TVs, game consoles) while it fetches a whole mix.

One Throttle per run. It can be switched on and off while the downloads run (the CLI's T key); Soulseek
and YouTube/SoundCloud both follow the switch straight away.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Callable

log = logging.getLogger("mixgrab")

DEFAULTS = {"enabled": True, "speed": 2.0, "upload": 0.25, "parallel": 2}


class Throttle:
    def __init__(self, cfg: dict | None = None, enabled: bool | None = None):
        t = {**DEFAULTS, **((cfg or {}).get("throttle") or {})}
        self.on = bool(t["enabled"] if enabled is None else enabled)
        self.speed = max(0.0, float(t["speed"]))         # MB/s: Soulseek's cap, and YouTube/SoundCloud's together
        self.upload = max(0.0, float(t["upload"]))       # MB/s for what Soulseek peers fetch from your share
        self.parallel = max(1, int(t["parallel"]))       # tracks downloading at once
        self._lock = threading.Lock()
        self._next = 0.0
        self._listeners: list[Callable[[], None]] = []

    def describe(self) -> str:
        cap = f"{self.speed:g} MB/s each from Soulseek and YouTube" if self.speed else "no speed cap"
        return f"{cap}, {self.parallel} track{'s' if self.parallel != 1 else ''} at a time"

    def listen(self, fn: Callable[[], None]) -> None:
        """fn() runs (on the event loop) whenever the throttle is switched."""
        self._listeners.append(fn)

    def set(self, on: bool) -> None:
        self.on = on
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:
                log.debug("throttle listener failed", exc_info=True)

    def toggle(self) -> None:
        self.set(not self.on)

    def slsk_kbps(self) -> tuple[int, int]:
        """(download, upload) limits for aioslsk in KB/s; 0 = unlimited."""
        if not self.on:
            return 0, 0
        return int(self.speed * 1000), int(self.upload * 1000)

    def pace(self, n: int) -> None:
        """Called from a download thread after n more bytes arrived: sleeps long enough to keep everything
        that is paced together under the cap. Sleeping in yt-dlp's progress hook holds off its next read,
        so the connection really slows down. No catching up after a pause."""
        if not self.on or not self.speed or n <= 0:
            return
        with self._lock:
            now = time.monotonic()
            self._next = max(self._next, now) + n / (self.speed * 1e6)
            wait = self._next - now
        if wait > 0:
            time.sleep(min(wait, 5))

    def meter(self, progress: Callable[[int, int], None] = lambda done, total: None):
        """A progress callback for one download (cumulative bytes, as yt-dlp reports them) that paces it."""
        seen = [0]

        def hook(done: int, total: int) -> None:
            progress(done, total)
            if done < seen[0]:                 # a new file (yt-dlp fetches audio and video parts separately)
                seen[0] = 0
            self.pace(done - seen[0])
            seen[0] = done
        return hook


class Slots:
    """asyncio.Semaphore whose size can change while tasks wait on it."""

    def __init__(self, size: Callable[[], int]):
        self.size = size
        self.busy = 0
        self._cond: asyncio.Condition | None = None

    def _c(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    async def __aenter__(self):
        c = self._c()
        async with c:
            await c.wait_for(lambda: self.busy < max(1, self.size()))
            self.busy += 1

    async def __aexit__(self, *exc):
        c = self._c()
        async with c:
            self.busy -= 1
            c.notify_all()

    def poke(self) -> None:
        """The size may have grown: let waiters look again (call on the event loop)."""
        c = self._c()

        async def wake():
            async with c:
                c.notify_all()
        asyncio.get_running_loop().create_task(wake())
