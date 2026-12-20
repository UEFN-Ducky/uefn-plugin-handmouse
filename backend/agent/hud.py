"""What the agent is doing, for everything that shows it: the on-screen bar, the panels and the cursor ring.

One JSON file (local_dir/agent/hud.json) holds it; the Board replaces it whole on each change. The
on-screen bar is its own process (hud_src, run by the Hand Mouse venv's pythonw with tkinter): it reads
the file 30 times a second and writes hud_stop when the person presses Stop.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

STATES = ("off", "ready", "listening", "sending", "thinking", "speaking", "acting", "paused", "stopped", "done",
          "needs_ok")
ACTIVE = ("sending", "thinking", "speaking", "acting", "paused")  # the agent is busy: stop keys are armed
# a passing state falls back to the base (ready / off) after this many seconds without news
EXPIRE_S = {"sending": 30, "thinking": 90, "speaking": 30, "acting": 30, "paused": 30, "stopped": 5, "done": 5,
            "needs_ok": 120}
SPEEDS = {  # Skydive-style action speed: typing pace per character, agent cursor glide
    "deliberate": {"type_s": 0.03, "glide_s": 0.7},
    "balanced": {"type_s": 0.008, "glide_s": 0.35},
    "fast": {"type_s": 0.002, "glide_s": 0.15},
}
TRANSCRIPT_MAX = 8
LINE_MAX = 240
ESC_VK = 0x1B
DOUBLE_ESC_S = 1.0


def child_env() -> dict:
    """Environment for the venv's Python children: Ducky's own Tcl/Python paths break their tkinter
    (Tcl version conflict) and imports. Run them with cwd = their own folder too: Ducky's cwd holds its
    own Python extension modules."""
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("TCL_LIBRARY", "TK_LIBRARY", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP")}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def speed(name: str) -> dict:
    return SPEEDS.get(str(name or "").lower(), SPEEDS["balanced"])


def settle(view: dict, base: str, now: float) -> dict:
    """A passing state that is too old turns back into the base state."""
    st = view.get("state", "off")
    limit = EXPIRE_S.get(st)
    if limit is not None and now - float(view.get("t", 0)) > limit:
        return {"state": base, "t": now}
    return view


class DoubleEsc:
    """Esc pressed twice within DOUBLE_ESC_S: step(down, now) -> True on the second press."""

    def __init__(self, window: float = DOUBLE_ESC_S):
        self.window, self.was, self.last = window, False, -1e9

    def step(self, down: bool, now: float) -> bool:
        pressed = down and not self.was
        self.was = down
        if not pressed:
            return False
        if now - self.last <= self.window:
            self.last = -1e9
            return True
        self.last = now
        return False


class Board:
    """The agent's live state + the conversation, written to hud.json for every viewer."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / "hud.json"
        self.lock = threading.Lock()
        self.base = "off"
        self.view: dict = {"state": "off", "t": time.time()}
        self.transcript: list[dict] = []
        self.marks: list[dict] = []
        self.level = 0.0
        self.partial = ""  # your words so far while you talk
        self.mic = False  # listening is on (the bar's Mic switch)
        self.pinned = True  # the bar always shows, even when nothing happens
        self.ready_line = ""  # what 'ready' says when nobody gives a line (one steady text, no flicker)
        self.speed = "balanced"

    def set(self, state: str, **fields) -> dict:
        if state not in STATES:
            raise ValueError(f"unknown state {state!r}")
        with self.lock:
            if state in ("off", "ready"):
                self.base = state
            if state == "ready" and not fields.get("line"):
                fields["line"] = self.ready_line
            self.view = {"state": state, "t": time.time(), **{k: v for k, v in fields.items() if v is not None}}
            if state != "listening":
                self.level = 0.0
            if state not in ("listening", "sending"):
                self.partial = ""
        return self.write()

    def set_partial(self, text: str) -> None:
        """Live words while the person talks ('' clears them); shown as their line in progress."""
        with self.lock:
            self.partial = " ".join(str(text or "").split())[:LINE_MAX]
        self.write()

    def set_level(self, level: float) -> None:
        """Mic loudness 0..1 while listening (the bar's level meter); written by the next set/write."""
        lvl, now = max(0.0, min(1.0, float(level))), time.monotonic()
        with self.lock:
            moved = abs(lvl - self.level) >= 0.01
            self.level = lvl
            due = now - getattr(self, "_level_at", 0.0) >= 0.2  # at most 5 writes a second for the meter
            if due and moved:
                self._level_at = now
        if due and moved:
            self.write()

    def say(self, who: str, text: str) -> None:
        line = " ".join(str(text or "").split())[:LINE_MAX]
        if not line:
            return
        with self.lock:
            last = self.transcript[-1] if self.transcript else None
            if last and last["who"] == who and who != "you" and time.time() - last["t"] < 30:
                joined = (last["text"] + " " + line)[-LINE_MAX:]  # the next sentence of the same reply
                self.transcript[-1] = {"who": who, "text": joined, "t": time.time()}
            else:
                self.transcript = (self.transcript + [{"who": who, "text": line, "t": time.time()}])[-TRANSCRIPT_MAX:]
        self.write()

    def mark(self, kind: str, box: list | None = None, text: str = "", ttl: float = 20) -> dict:
        """kind point | box | note on screen pixels; box = [x, y, w, h] (a point is w = h = 0)."""
        m = {"kind": kind, "box": [int(v) for v in (box or [0, 0, 0, 0])][:4], "text": str(text or "")[:120],
             "until": time.time() + max(1.0, float(ttl))}
        with self.lock:
            self.marks = (self.marks + [m])[-6:]
        self.write()
        return m

    def clear_marks(self) -> None:
        with self.lock:
            self.marks = []
        self.write()

    def snapshot(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self.lock:
            v = settle(self.view, self.base, now)
            if v is not self.view and v["state"] == "ready":
                v["line"] = self.ready_line
            self.view = v
            return {**v, "base": self.base, "level": round(self.level, 3), "speed": self.speed, "partial": self.partial,
                    "mic": self.mic, "pinned": self.pinned,
                    "glide_s": speed(self.speed)["glide_s"], "transcript": list(self.transcript),
                    "marks": [m for m in self.marks if m["until"] > now], "now": now}

    def active(self) -> bool:
        return self.snapshot()["state"] in ACTIVE

    def write(self) -> dict:
        snap = self.snapshot()
        tmp = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(snap), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass  # the bar is reading it: the next write lands
        return snap


class Overlay:
    """The on-screen bar process and the stop watcher that runs beside it."""

    POLL_S = 0.03

    def __init__(self, board: Board, on_stop, panic_vk: int = 0x7B, on_mic=None, on_close=None):
        self.board, self.on_stop, self.panic_vk = board, on_stop, panic_vk
        self.on_mic = on_mic  # on_mic(True/False): the bar's Mic switch was clicked
        self.on_close = on_close  # on_close(): the bar's close button: everything off
        self.proc: subprocess.Popen | None = None
        self.done = threading.Event()
        self.thread: threading.Thread | None = None

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, python: Path, script: str) -> dict:
        if sys.platform != "win32":
            return {"ok": False, "error": "The on-screen bar is on Windows only."}
        if self.running():
            return {"ok": True, "running": True}
        if not Path(python).exists():
            return {"ok": False, "error": "The on-screen bar needs Hand Mouse's setup (its Python with tkinter)."}
        folder = self.board.path.parent
        src = folder / "hud_main.py"
        src.write_text(script, encoding="utf-8")
        for name in ("hud_stop", "hud_quit", "hud_mic"):
            (folder / name).unlink(missing_ok=True)
        self.proc = subprocess.Popen([str(python), str(src), "--dir", str(folder), "--parent", str(os.getpid())],
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                     env=child_env(), cwd=str(folder),
                                     stdout=subprocess.DEVNULL, stderr=open(folder / "hud.log", "w", encoding="utf-8"))
        self.done.clear()
        self.thread = threading.Thread(target=self._watch, daemon=True, name="handmouse-agent-hud")
        self.thread.start()
        return {"ok": True, "running": True}

    def stop(self) -> None:
        self.done.set()
        if self.proc is not None and self.proc.poll() is None:
            try:
                (self.board.path.parent / "hud_quit").write_text("1", encoding="utf-8")
                self.proc.wait(2)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
        self.proc = None

    def _watch(self) -> None:
        import ctypes
        key = ctypes.windll.user32.GetAsyncKeyState
        esc = DoubleEsc()
        stop_file = self.board.path.parent / "hud_stop"
        mic_file = self.board.path.parent / "hud_mic"
        while not self.done.wait(self.POLL_S):
            reason = ""
            if mic_file.exists():
                try:
                    said = mic_file.read_text(encoding="utf-8").strip()
                    mic_file.unlink(missing_ok=True)
                    if said == "close" and self.on_close is not None:
                        threading.Thread(target=self.on_close, daemon=True).start()
                    elif said != "close" and self.on_mic is not None:
                        threading.Thread(target=self.on_mic, args=(said == "on",), daemon=True).start()
                except OSError:
                    pass  # the bar is still writing it: next poll
            if stop_file.exists():
                stop_file.unlink(missing_ok=True)
                reason = "Stop button"
            elif self.board.active():  # keys only count while the agent is busy
                if esc.step(bool(key(ESC_VK) & 0x8000), time.monotonic()):
                    reason = "Esc twice"
                elif key(self.panic_vk) & 0x8000:
                    reason = "panic key"
            else:
                esc.step(False, time.monotonic())
            if reason:
                try:
                    self.on_stop(reason)
                except Exception:  # a stop that failed to report still stopped
                    pass
