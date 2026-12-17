"""The person always wins: while the agent drives, the panic key stops it and moving the mouse takes over.

No global hooks: a watcher polls only while a Drive action runs (every 15 ms), then ends.
"""

from __future__ import annotations

import sys
import threading

PANIC_VK = {"F12": 0x7B, "PAUSE": 0x13, "END": 0x23}
POLL_S = 0.015
TOLERANCE_PX = 12  # cursor drift this far from where the agent put it = the person moved it


def took_over(cursor: tuple[int, int] | None, expected: tuple[int, int] | None, tol: int = TOLERANCE_PX) -> bool:
    if cursor is None or expected is None:
        return False
    return abs(cursor[0] - expected[0]) > tol or abs(cursor[1] - expected[1]) > tol


class Guard:
    """with Guard(stop, 'F12') as g: ... g.expect(x, y) after each agent move. g.reason says why it stopped."""

    def __init__(self, stop: threading.Event, panic_key: str = "F12"):
        self.stop = stop
        self.vk = PANIC_VK.get(str(panic_key).upper(), 0x7B)
        self.expected: tuple[int, int] | None = None
        self.reason: str | None = None
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def expect(self, x: int, y: int) -> None:
        with self._lock:
            self.expected = (int(x), int(y))

    def moving(self) -> None:
        """The agent is about to move the cursor: don't judge until expect() names where it went."""
        with self._lock:
            self.expected = None

    def _cursor(self):
        import ctypes
        from ctypes import wintypes
        p = wintypes.POINT()
        return (p.x, p.y) if ctypes.windll.user32.GetCursorPos(ctypes.byref(p)) else None

    def _loop(self) -> None:
        import ctypes
        key = ctypes.windll.user32.GetAsyncKeyState
        key(self.vk)  # clear the 'pressed since last call' bit
        with self._lock:
            self.expected = self._cursor()  # where the person left it
        while not self._done.wait(POLL_S):
            if key(self.vk) & 0x8001:
                self.reason = "panic key"
            else:
                with self._lock:
                    exp = self.expected
                if took_over(self._cursor(), exp):
                    self.reason = "you moved the mouse"
            if self.reason:
                self.stop.set()
                return

    def __enter__(self):
        if sys.platform == "win32":
            self._thread = threading.Thread(target=self._loop, daemon=True, name="handmouse-agent-guard")
            self._thread.start()
        return self

    def __exit__(self, *exc):
        self._done.set()
        if self._thread is not None:
            self._thread.join(1.0)
