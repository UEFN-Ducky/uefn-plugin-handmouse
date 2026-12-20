"""Ears: hold the talk key, speak, let go. The words, and what the hand points at, go to a Ducky chat.

The microphone is Windows' own waveIn (winmm) through ctypes; transcription is Ducky's own
speech-to-text (offline Whisper or OpenAI, as Settings → Voice picks). The listener runs only after it is turned on and
turns itself off after IDLE_S without a talk.
"""

from __future__ import annotations

import array
import collections
import io
import math
import sys
import threading
import time
import wave

RATE = 16000
MAX_TALK_S = 60
MAX_TURN_S = 15  # hands-free: a turn is cut here even if the room never goes quiet
IDLE_S = 30 * 60
POLL_S = 0.02
PARTIAL_S = 1.2  # live words on the bar: the audio so far is transcribed this often while you talk
SILENT = 0.008  # loudest 100 ms under this: the mic heard nothing (quiet mics speak around 0.02-0.05)
DEAD_MIC, SILENT_WARN_S = 0.0008, 8.0  # never louder than this in SILENT_WARN_S: the mic gives nothing
GAIN_TARGET, GAIN_MAX = 20000, 16.0  # quiet recordings are raised to this peak before speech to text
# what Whisper writes for silence or noise; never a request on its own
NOISE = {"you", "thank you", "thanks", "thanks for watching", "thank you for watching", "bye", "okay", "so",
         "uh", "um", "hmm", "thank you very much", "please subscribe"}
VOICE_NOTE = ("[Hand Mouse voice] The person is talking out loud and can't see or click this chat. Never use "
              "ducky_ask_user or any question card: ask in one short sentence in your reply (say the choices "
              "in words) and end your turn; their next voice message is the answer. Keep replies short: they are "
              "spoken.")


# ---------- pure ----------

def wav_bytes(pcm: bytes, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def rms_level(pcm: bytes) -> float:
    """Loudness of 16-bit mono audio as 0..1 (normal speech lands around 0.2-0.6)."""
    if len(pcm) < 2:
        return 0.0
    a = array.array("h", pcm[: len(pcm) // 2 * 2])
    rms = math.sqrt(sum(s * s for s in a) / len(a))
    return min(1.0, rms / 4000.0)


def peak_level(pcm: bytes, step: int = RATE * 2 // 10) -> float:
    """Loudest 100 ms of the recording, 0..1."""
    return max((rms_level(pcm[i:i + step]) for i in range(0, len(pcm), step)), default=0.0)


def boost(pcm: bytes) -> bytes:
    """Raise a quiet recording so its loudest sample is near GAIN_TARGET (at most GAIN_MAX times)."""
    a = array.array("h", pcm[: len(pcm) // 2 * 2])
    peak = max((abs(s) for s in a), default=0)
    if not peak or peak >= GAIN_TARGET:
        return pcm
    g = min(GAIN_MAX, GAIN_TARGET / peak)
    return array.array("h", (max(-32768, min(32767, int(s * g))) for s in a)).tobytes()


def is_noise(words: str) -> bool:
    """Whisper's words for silence ('you', 'Thank you.'), or nothing but punctuation."""
    w = " ".join("".join(ch for ch in str(words or "").lower() if ch.isalnum() or ch.isspace()).split())
    return not w or w in NOISE


class Vad:
    """Hands-free: speech starts when the level stays above the room's noise for START_S and ends after
    END_S of quiet. step(level, now) -> 'start' | 'end' | None. Turns under MIN_S are dropped."""

    START_S, END_S, MIN_S = 0.15, 0.8, 0.4
    END_FRAC = 0.25  # while talking, under this share of the turn's loudest is quiet (a fan or hum ends turns too)

    def __init__(self):
        self.floor = 0.003  # start low and learn up: a high start deafens quiet mics until it adapts
        self.talking = False
        self.turn_peak = 0.0
        self.above_since = self.quiet_since = self.began = None

    def threshold(self) -> float:
        return max(0.012, self.floor * 3.5)  # low floor: quiet mics must still start a turn

    def step(self, level: float, now: float) -> str | None:
        loud = level > self.threshold()
        if not self.talking:
            if not loud:
                self.floor += (level - self.floor) * 0.05  # learn the room while nobody talks
                self.above_since = None
                return None
            if self.above_since is None:
                self.above_since = now
            if now - self.above_since >= self.START_S:
                self.talking, self.began, self.quiet_since, self.turn_peak = True, self.above_since, None, level
                return "start"
            return None
        self.turn_peak = max(self.turn_peak, level)
        if level > max(self.threshold(), self.turn_peak * self.END_FRAC):
            self.quiet_since = None
            return None
        if self.quiet_since is None:
            self.quiet_since = now
        if now - self.quiet_since >= self.END_S:
            self.talking, self.above_since = False, None
            self.floor = max(self.floor, level / 2)  # the 'quiet' that ended it is the room now: no instant re-start
            return "end" if self.quiet_since - self.began >= self.MIN_S else "drop"
        return None

    def reset(self) -> None:
        self.talking, self.above_since, self.quiet_since, self.turn_peak = False, None, None, 0.0


def hear(audio: str, transcribe, panel_call, note=lambda line: None) -> dict:
    """Words from a base64 16 kHz WAV with whatever speech engine this Ducky has.

    transcribe = the app's transcribe_audio; panel_call(name, args, timeout) = a Ducky-Backend
    panel method (its offline Whisper). An app that picks engines itself does it all; an older
    one gets: offline Whisper if set up, then OpenAI, then offline Whisper set up once (~580 MB)."""
    try:
        return transcribe(audio, "audio/wav", setup_offline=True)
    except TypeError:
        pass
    errors: list[str] = []

    def offline(setup: bool) -> dict | None:
        try:
            if not panel_call("voice_whisper_installed", {}, 15):
                if not setup:
                    return None
                note("First time: setting up offline speech (about 580 MB)")
                done = panel_call("voice_whisper_install", {}, None) or {}
                if not done.get("ok"):
                    errors.append(str(done.get("error") or "Offline speech setup failed."))
                    return None
            out = panel_call("voice_whisper_transcribe", {"b64_audio": audio}, 180) or {}
        except Exception as exc:  # no Ducky-Backend method: this app has no offline speech
            errors.append(f"Offline speech: {exc}")
            return None
        if out.get("ok"):
            return out
        errors.append(str(out.get("error") or "Offline speech failed."))
        return None

    out = offline(False)
    if out:
        return out
    cloud = transcribe(audio, "audio/wav")
    if cloud.get("ok"):
        return cloud
    errors.append(str(cloud.get("error") or "OpenAI speech failed."))
    out = None if errors[:-1] else offline(True)  # set up only when offline wasn't tried and broken
    return out or {"ok": False, "error": " · ".join(dict.fromkeys(errors))}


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
        return f"{words}\n\n{VOICE_NOTE}"
    return (f"{words}\n\n[Hand Mouse] The person was {line}. 'that' / 'this' / 'here' means it. "
            f"Act with the handmouse_agent_* tools (target it by that name, or look first).\n{VOICE_NOTE}")


# ---------- Windows ----------

def mic_names() -> list[str]:
    """Windows' recording devices, in device-id order (names cut to 31 characters, as winmm gives them)."""
    import ctypes
    w = ctypes.windll.winmm
    buf = ctypes.create_string_buffer(80)  # WAVEINCAPSW: the name starts at byte 8
    out = []
    for i in range(w.waveInGetNumDevs()):
        out.append(ctypes.wstring_at(ctypes.addressof(buf) + 8) if not w.waveInGetDevCapsW(i, buf, 80) else f"Device {i}")
    return out


def mic_id(name: str) -> int:
    """The device id for a saved mic name ('' or gone = Windows' default, WAVE_MAPPER)."""
    if name:
        for i, n in enumerate(mic_names()):
            if n == name or n.startswith(name[:31]):
                return i
    return 0xFFFFFFFF


class Recorder:
    """16 kHz mono 16-bit from a microphone (device id; default = Windows' default), in 100 ms buffers."""

    def __init__(self, device: int = 0xFFFFFFFF):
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
        if self.w.waveInOpen(ctypes.byref(self.h), device, ctypes.byref(fmt), None, None, 0):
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

    def pump(self) -> list[bytes]:
        """Collect finished buffers and hand them back to Windows; returns the new ones."""
        new = []
        for hd, b in zip(self.hdrs, self.bufs):
            if hd.dwFlags & 0x1:  # WHDR_DONE
                new.append(b.raw[:hd.dwBytesRecorded])
                hd.dwFlags &= ~0x1
                self.w.waveInAddBuffer(self.h, self.ct.byref(hd), self.ct.sizeof(self.HDR))
        self.chunks += new
        return new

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

    def __init__(self, vks: list[int], on_talk, element_at=None, held=None, on_state=None, on_level=None,
                 hands_free: bool = False, muted=None, on_partial=None, device: int = 0xFFFFFFFF, on_silent=None,
                 busy=None):
        self.busy = busy  # busy(): the last turn is still being transcribed; new talk waits (no pile-up)
        self.device, self.on_silent = device, on_silent  # on_silent(): the mic gave only silence for SILENT_WARN_S
        self.vks, self.on_talk, self.element_at = vks, on_talk, element_at
        self.on_partial, self._p_busy, self._p_at = on_partial, False, 0.0  # on_partial(pcm): live words
        # what the mic hears, for the status and the bar: level now, recent peak, turns sent and dropped
        self.level_now, self.peak, self.turns, self.dropped, self.threshold = 0.0, 0.0, 0, 0, 0.0
        self.held, self.on_state, self.on_level = held, on_state, on_level
        self.hands_free, self.muted = hands_free, muted  # muted(): Ducky is speaking, don't listen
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

    def _partial(self, pcm_parts: list[bytes]) -> None:
        """Every PARTIAL_S while talking, the audio so far to on_partial on its own thread (one at a time)."""
        now = time.monotonic()
        if self.on_partial is None or self._p_busy or now - self._p_at < PARTIAL_S:
            return
        self._p_at, self._p_busy = now, True
        pcm = b"".join(pcm_parts)

        def run():
            try:
                self.on_partial(pcm)
            except Exception:  # live words are a nicety: the final transcript still comes
                pass
            finally:
                self._p_busy = False

        threading.Thread(target=run, daemon=True, name="handmouse-agent-partial").start()

    def _level(self, chunks: list[bytes]) -> None:
        if chunks and self.on_level is not None:
            self.on_level(rms_level(chunks[-1]))

    def _finish(self, pcm: bytes) -> None:
        self._set("sending")
        pointed = cursor_and_window()
        if self.element_at is not None:
            pointed["element"] = self.element_at(pointed["x"], pointed["y"])
        threading.Thread(target=self._send, args=(pcm, pointed), daemon=True).start()

    def _hands_free(self):
        """Always listening (Skydive style): the voice detector cuts turns; the talk key still works."""
        import ctypes
        key = ctypes.windll.user32.GetAsyncKeyState
        try:
            rec = Recorder(self.device)
        except RuntimeError as exc:
            self.on_talk(b"", {"error": str(exc)})
            return
        vad, pre, turn = Vad(), collections.deque(maxlen=4), None  # 0.4 s kept from before the start
        opened, warned = time.monotonic(), False
        try:
            while not self.stop_ev.wait(POLL_S):  # no idle timeout: hands-free stays on until turned off
                new = rec.pump()
                rec.chunks.clear()
                if (self.muted is not None and self.muted()) or (turn is None and self.busy is not None and self.busy()):
                    vad.reset()
                    turn = None
                    continue
                pushed = self._down(key)
                for ch in new:
                    lvl = rms_level(ch)
                    self.level_now, self.peak, self.threshold = lvl, max(lvl, self.peak * 0.97), vad.threshold()
                    self.loudest = max(getattr(self, "loudest", 0.0), lvl)
                    if not warned and self.loudest < DEAD_MIC and time.monotonic() - opened > SILENT_WARN_S:
                        warned = True  # a muted or virtual mic gives exact silence: say so once
                        if self.on_silent is not None:
                            self.on_silent()
                    if self.on_level is not None:
                        self.on_level(lvl)  # the bar's meter moves whenever the mic hears something
                    ev = "start" if pushed and turn is None else vad.step(1.0 if pushed else lvl, time.monotonic())
                    if turn is None and ev == "start":
                        turn = list(pre)
                        self.last = self._p_at = time.monotonic()
                        self._set("listening")
                    if turn is not None:
                        turn.append(ch)
                        self._partial(turn)
                        if len(turn) * 0.1 > MAX_TURN_S:
                            ev = "end"
                    else:
                        pre.append(ch)
                    if turn is not None and ev in ("end", "drop"):
                        pcm, turn = b"".join(turn), None
                        pre.clear()
                        if ev == "end":
                            self.turns += 1
                            self._finish(pcm)
                        else:
                            self.dropped += 1
                            self._set("ready")
        finally:
            rec.stop()

    def _listen(self):
        if self.hands_free:
            return self._hands_free()
        import ctypes
        key = ctypes.windll.user32.GetAsyncKeyState
        while not self.stop_ev.wait(POLL_S):
            if time.monotonic() - self.last > IDLE_S:
                return
            if not self._down(key):
                continue
            self.last = time.monotonic()
            try:
                rec = Recorder(self.device)
            except RuntimeError as exc:
                self.on_talk(b"", {"error": str(exc)})
                while self._down(key) and not self.stop_ev.wait(POLL_S):
                    pass
                continue
            self._set("listening")
            self._p_at = t0 = time.monotonic()
            while self._down(key) and time.monotonic() - t0 < MAX_TALK_S and not self.stop_ev.wait(POLL_S):
                self._level(rec.pump())
                self._partial(rec.chunks)
            self._finish(rec.stop())
