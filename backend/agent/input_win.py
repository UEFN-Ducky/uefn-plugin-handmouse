"""Hands for Drive mode: real mouse and keyboard through SendInput.

Planners turn an action into event records (pure, testable anywhere); send() posts them.
Every event carries TAG in dwExtraInfo so the takeover watcher can tell the agent's input
from the person's. Keys and buttons the agent holds are tracked so stop lets go of them.
"""

from __future__ import annotations

import sys
import threading
import time

TAG = 0x484D4147  # "HMAG": Hand Mouse agent

KEYUP, UNICODE = 0x0002, 0x0004
M_MOVE, M_ABS, M_VDESK, M_WHEEL = 0x0001, 0x8000, 0x4000, 0x0800
BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
VK_RETURN = 0x0D
TYPE_PAUSE_S = 0.008  # per character: some apps drop bursts

_held_lock = threading.Lock()
_held: set = set()  # ("key", vk) or ("button", name) the agent pressed and has not let go of


# ---------- planners (pure) ----------

def abs_xy(x: float, y: float, vscreen: tuple[int, int, int, int]) -> tuple[int, int]:
    """Screen pixel -> 0..65535 over the virtual desktop (left, top, width, height)."""
    left, top, w, h = vscreen
    if w <= 1 or h <= 1:
        raise ValueError("bad virtual screen")
    nx = round((x - left) * 65535 / (w - 1))
    ny = round((y - top) * 65535 / (h - 1))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def plan_chord(vks: list[int]) -> list[tuple]:
    """Press in order, let go in reverse: ctrl+shift+t."""
    return [("key", vk, False) for vk in vks] + [("key", vk, True) for vk in reversed(vks)]


def plan_text(text: str) -> list[list[tuple]]:
    """One group per character (sent with a short pause between). Newlines press Return."""
    groups = []
    for ch in str(text):
        if ch == "\n":
            groups.append(plan_chord([VK_RETURN]))
            continue
        units = ch.encode("utf-16-le")
        codes = [int.from_bytes(units[i:i + 2], "little") for i in range(0, len(units), 2)]
        groups.append([("uni", c, False) for c in codes] + [("uni", c, True) for c in codes])
    return groups


def plan_click(x: float, y: float, vscreen, button: str = "left", count: int = 1) -> list[tuple]:
    if button not in BUTTONS:
        raise ValueError("button is left, right or middle")
    down, up = BUTTONS[button]
    ax, ay = abs_xy(x, y, vscreen)
    out = [("mouse", M_MOVE | M_ABS | M_VDESK, ax, ay, 0)]
    for _ in range(max(1, min(3, int(count)))):
        out += [("mouse", down, 0, 0, 0), ("mouse", up, 0, 0, 0)]
    return out


def plan_drag(x1, y1, x2, y2, vscreen, steps: int = 12) -> list[tuple]:
    down, up = BUTTONS["left"]
    out = [("mouse", M_MOVE | M_ABS | M_VDESK, *abs_xy(x1, y1, vscreen), 0), ("mouse", down, 0, 0, 0)]
    for i in range(1, steps + 1):
        out.append(("mouse", M_MOVE | M_ABS | M_VDESK, *abs_xy(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, vscreen), 0))
    return out + [("mouse", up, 0, 0, 0)]


def plan_scroll(x, y, notches: int, vscreen) -> list[tuple]:
    """notches > 0 scrolls down."""
    return [("mouse", M_MOVE | M_ABS | M_VDESK, *abs_xy(x, y, vscreen), 0),
            ("mouse", M_WHEEL, 0, 0, -120 * int(notches))]


def track(records: list[tuple], held: set) -> None:
    """Keep `held` in step with what the records press and let go of."""
    for r in records:
        if r[0] == "key":
            (held.discard if r[2] else held.add)(("key", r[1]))
        elif r[0] == "mouse":
            for name, (d, u) in BUTTONS.items():
                if r[1] & d:
                    held.add(("button", name))
                if r[1] & u:
                    held.discard(("button", name))


def release_records(held: set) -> list[tuple]:
    out = []
    for kind, what in sorted(held, key=str):
        if kind == "key":
            out.append(("key", what, True))
        elif kind == "button":
            out.append(("mouse", BUTTONS[what][1], 0, 0, 0))
    return out


# ---------- Windows ----------

def _api():
    import ctypes
    from ctypes import wintypes

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    user32 = ctypes.windll.user32
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    return ctypes, INPUT, user32


def virtual_screen() -> tuple[int, int, int, int]:
    import ctypes
    m = ctypes.windll.user32.GetSystemMetrics
    return m(76), m(77), m(78), m(79)  # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN


def send(records: list[tuple]) -> int:
    """Post records; returns how many Windows accepted. Held state follows what was sent."""
    if sys.platform != "win32":
        raise RuntimeError("Input is on Windows only.")
    if not records:
        return 0
    ctypes, INPUT, user32 = _api()
    arr = (INPUT * len(records))()
    for i, r in enumerate(records):
        if r[0] == "mouse":
            arr[i].type = 0
            mi = arr[i].u.mi
            mi.dwFlags, mi.dx, mi.dy = r[1], r[2], r[3]
            mi.mouseData = r[4] & 0xFFFFFFFF
            mi.dwExtraInfo = TAG
        else:
            arr[i].type = 1
            ki = arr[i].u.ki
            if r[0] == "uni":
                ki.wVk, ki.wScan, ki.dwFlags = 0, r[1], UNICODE | (KEYUP if r[2] else 0)
            else:
                ki.wVk, ki.dwFlags = r[1], KEYUP if r[2] else 0
            ki.dwExtraInfo = TAG
    sent = int(user32.SendInput(len(records), arr, ctypes.sizeof(INPUT)))
    with _held_lock:
        track(records[:sent], _held)
    return sent


def type_text(text: str, stop: threading.Event | None = None, pace: float = TYPE_PAUSE_S) -> int:
    """Type character by character, `pace` seconds apart (the action speed); stops early (and returns
    the count) when `stop` is set."""
    n = 0
    for group in plan_text(text):
        if stop is not None and stop.is_set():
            break
        if send(group) != len(group):
            break
        n += 1
        time.sleep(max(0.001, float(pace)))
    return n


def release_all() -> list[str]:
    """Let go of every key and button the agent still holds."""
    with _held_lock:
        recs = release_records(_held)
        names = [f"{k}:{v}" for k, v in sorted(_held, key=str)]
    if recs and sys.platform == "win32":
        send(recs)
    with _held_lock:
        _held.clear()
    return names
