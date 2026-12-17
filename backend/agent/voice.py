"""Ears: hold the talk key, speak, let go. The words, and what the hand points at, go to a Ducky chat.

The microphone is Windows' own waveIn (winmm) through ctypes; transcription is Ducky's own
OpenAI speech-to-text with the person's key. The listener runs only after it is turned on and
turns itself off after IDLE_S without a talk.
"""

from __future__ import annotations

import io
import sys
import threading
import time
import wave

RATE = 16000
MAX_TALK_S = 60
IDLE_S = 30 * 60
POLL_S = 0.02


# ---------- pure ----------

def wav_bytes(pcm: bytes, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def describe_pointed(p: dict | None) -> str:
    """One line about where the person pointed, for the chat agent."""
    if not p:
        return ""
    at = f"screen ({p.get('x')},{p.get('y')})"
    el = p.get("element") or {}
    what = f"{el.get('role')} '{el.get('name')}'" if el.get("name") else (el.get("role") or "")
    win = f" in window '{p['window']}'" if p.get("window") else ""
    return f"pointing at {what}{win} at {at}".replace("  ", " ").strip() if what else f"pointing{win} at {at}"


def compose_message(words: str, pointed: dict | None) -> str:
    words = " ".join(str(words or "").split())
    line = describe_pointed(pointed)
    if not line:
        return words
    return (f"{words}\n\n[Hand Mouse] The person was {line}. 'that' / 'this' / 'here' means it. "
            "Act with the handmouse_agent_* tools (target it by that name, or look first).")


# ---------- Windows ----------

class Recorder:
    """16 kHz mono 16-bit from the default microphone, in 100 ms buffers."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD), ("nSamplesPerSec", wintypes.DWORD),
                        ("nAvgBytesPerSec", wintypes.DWORD), ("nBlockAlign", wintypes.WORD),
                        ("wBitsPerSample", wintypes.WORD), ("cbSize", wintypes.WORD)]

        class WAVEHDR(ctypes.Structure):
            pass

        WAVEHDR._fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD),
                            ("dwBytesRecorded", wintypes.DWORD), ("dwUser", ctypes.c_size_t),
                            ("dwFlags", wintypes.DWORD), ("dwLoops", wintypes.DWORD),
                            ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]
        self.ct, self.HDR = ctypes, WAVEHDR
        self.w = ctypes.windll.winmm
        self.h = ctypes.c_void_p()
        fmt = WAVEFORMATEX(1, 1, RATE, RATE * 2, 2, 16, 0)
        if self.w.waveInOpen(ctypes.byref(self.h), 0xFFFFFFFF, ctypes.byref(fmt), None, None, 0):  # WAVE_MAPPER
            raise RuntimeError("No microphone could be opened.")
        size = RATE * 2 // 10
        self.bufs = [ctypes.create_string_buffer(size) for _ in range(4)]
        self.hdrs = []
        for b in self.bufs:
            hd = WAVEHDR()
            hd.lpData, hd.dwBufferLength = ctypes.cast(b, ctypes.c_void_p), size
            self.w.waveInPrepareHeader(self.h, ctypes.byref(hd), ctypes.sizeof(WAVEHDR))
            self.w.waveInAddBuffer(self.h, ctypes.byref(hd), ctypes.sizeof(WAVEHDR))
            self.hdrs.append(hd)
        self.chunks: list[bytes] = []
        self.w.waveInStart(self.h)

    def pump(self) -> None:
        """Collect finished buffers and hand them back to Windows."""
        for hd, b in zip(self.hdrs, self.bufs):
            if hd.dwFlags & 0x1:  # WHDR_DONE
                self.chunks.append(b.raw[:hd.dwBytesRecorded])
                hd.dwFlags &= ~0x1
                self.w.waveInAddBuffer(self.h, self.ct.byref(hd), self.ct.sizeof(self.HDR))

    def stop(self) -> bytes:
        self.pump()
        self.w.waveInStop(self.h)
        self.w.waveInReset(self.h)
        for hd in self.hdrs:
            self.w.waveInUnprepareHeader(self.h, self.ct.byref(hd), self.ct.sizeof(self.HDR))
        self.w.waveInClose(self.h)
        return b"".join(self.chunks)


def cursor_and_window() -> dict:
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    p = wintypes.POINT()
    u.GetCursorPos(ctypes.byref(p))
    u.WindowFromPoint.restype = ctypes.c_void_p
    u.WindowFromPoint.argtypes = [wintypes.POINT]
    u.GetAncestor.restype = ctypes.c_void_p
    u.GetAncestor.argtypes = [ctypes.c_void_p, wintypes.UINT]
    root = u.GetAncestor(u.WindowFromPoint(p), 2)
    buf = ctypes.create_unicode_buffer(256)
    if root:
        u.GetWindowTextW(ctypes.c_void_p(root), buf, 256)
    return {"x": p.x, "y": p.y, "window": buf.value}


class Listener:
    """Hold the talk keys (or a 'talk' hand gesture: held() true) -> record; let go -> on_talk(pcm, pointed).
    Ends on stop() or after IDLE_S. state: ready | listening | sending, told to on_state as it changes."""

    def __init__(self, vks: list[int], on_talk, element_at=None, held=None, on_state=None):
        self.vks, self.on_talk, self.element_at = vks, on_talk, element_at
        self.held, self.on_state = held, on_state
        self.state, self.since = "ready", time.time()
        self.stop_ev = threading.Event()
        self.last = time.monotonic()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="handmouse-agent-ptt")

    def _set(self, state: str) -> None:
        self.state, self.since = state, time.time()
        if self.on_state is not None:
            try:
                self.on_state(state)
            except OSError:
                pass  # an indicator file that couldn't be written never stops listening

    def start(self):
        if sys.platform != "win32":
            raise RuntimeError("Push to talk is on Windows only.")
        self.thread.start()
        return self

    def stop(self):
        self.stop_ev.set()

    def alive(self) -> bool:
        return self.thread.is_alive()

    def _down(self, key) -> bool:
        return all(key(vk) & 0x8000 for vk in self.vks) or bool(self.held and self.held())

    def _send(self, pcm: bytes, pointed: dict) -> None:
        try:
            self.on_talk(pcm, pointed)
        finally:
            if self.state == "sending":
                self._set("ready")

    def _loop(self):
        try:
            self._listen()
        finally:
            self._set("off")

    def _listen(self):
        import ctypes
        key = ctypes.windll.user32.GetAsyncKeyState
        while not self.stop_ev.wait(POLL_S):
            if time.monotonic() - self.last > IDLE_S:
                return
            if not self._down(key):
                continue
            self.last = time.monotonic()
            try:
                rec = Recorder()
            except RuntimeError as exc:
                self.on_talk(b"", {"error": str(exc)})
                while self._down(key) and not self.stop_ev.wait(POLL_S):
                    pass
                continue
            self._set("listening")
            t0 = time.monotonic()
            while self._down(key) and time.monotonic() - t0 < MAX_TALK_S and not self.stop_ev.wait(POLL_S):
                rec.pump()
            pcm = rec.stop()
            self._set("sending")
            pointed = cursor_and_window()
            if self.element_at is not None:
                pointed["element"] = self.element_at(pointed["x"], pointed["y"])
            threading.Thread(target=self._send, args=(pcm, pointed), daemon=True).start()
