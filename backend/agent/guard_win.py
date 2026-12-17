"""The person always wins: while the agent drives, the panic key stops it and moving the mouse pauses it.

Moving the mouse pauses the agent (Skydive style): its next move waits until the mouse has been still
for STILL_S, then carries on. Holding on to the mouse for GIVE_UP_S stops the action.
No global hooks: a watcher polls only while a Drive action runs (every 15 ms), then ends.
"""

from __future__ import annotations

import sys
import threading
import time

PANIC_VK = {"F12": 0x7B, "PAUSE": 0x13, "END": 0x23}
POLL_S = 0.015
TOLERANCE_PX = 12  # cursor drift this far from where the agent put it = the person moved it
STILL_S = 0.8
GIVE_UP_S = 15.0


def took_over(cursor: tuple[int, int] | None, expected: tuple[int, int] | None, tol: int = TOLERANCE_PX) -> bool:
    if cursor is None or expected is None:
        return False
    return abs(cursor[0] - expected[0]) > tol or abs(cursor[1] - expected[1]) > tol


def pause_state(taken_at: float | None, moved_at: float | None, now: float) -> str:
    """'go' (nobody took over), 'wait' (the person has the mouse) or 'give_up' (held it too long)."""
    if taken_at is None:
        return "go"
    if now - taken_at >= GIVE_UP_S:
        return "give_up"
    if moved_at is not None and now - moved_at >= STILL_S:
        return "go"
    return "wait"


class Guard:
    """with Guard(stop, 'F12', on_pause) as g: ... g.moving() / g.expect(x, y) around each agent move.
    g.reason says why it stopped; on_pause(True/False) tells the bar."""

    def __init__(self, stop: threading.Event, panic_key: str = "F12", on_pause=None):
        self.stop = stop
        self.vk = PANIC_VK.get(str(panic_key).upper(), 0x7B)
        self.on_pause = on_pause
        self.expected: tuple[int, int] | None = None
        self.reason: str | None = None
        self.taken_at: float | None = None
        self.moved_at: float | None = None
        self._last: tuple[int, int] | None = None
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def expect(self, x: int, y: int) -> None:
        with self._lock:
            self.expected = (int(x), int(y))

    def moving(self) -> None:
        """The agent is about to move the cursor: wait while the person has it, then stop judging
        until expect() names where it went."""
        while True:
            with self._lock:
                st = pause_state(self.taken_at, self.moved_at, time.monotonic())
            if st == "go" or self.stop.is_set():
                break
            if st == "give_up":
                self.reason = "you kept the mouse"
                self.stop.set()
                break
            time.sleep(POLL_S)
        with self._lock:
            if self.taken_at is not None and not self.stop.is_set():
                self.taken_at = None
                if self.on_pause:
                    self.on_pause(False)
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
                self.stop.set()
                return
            cur = self._cursor()
            now = time.monotonic()
            with self._lock:
                if took_over(cur, self.expected):
                    if self.taken_at is None:
                        self.taken_at = now
                        if self.on_pause:
                            self.on_pause(True)
                    self.expected = cur  # follow the person's cursor from here
                if self.taken_at is not None and cur != self._last:
                    self.moved_at = now
                self._last = cur

    def __enter__(self):
        if sys.platform == "win32":
            self._thread = threading.Thread(target=self._loop, daemon=True, name="handmouse-agent-guard")
            self._thread.start()
        return self

    def __exit__(self, *exc):
        self._done.set()
        if self._thread is not None:
            self._thread.join(1.0)
