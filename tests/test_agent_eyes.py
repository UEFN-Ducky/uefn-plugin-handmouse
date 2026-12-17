"""Offline checks for backend/agent/eyes.py. Run: python tests/test_agent_eyes.py"""

import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import eyes  # noqa: E402


def test_fit_size():
    assert eyes.fit_size(800, 600) == (800, 600, 1.0)
    w, h, s = eyes.fit_size(2560, 1440)
    assert (w, h) == (1280, 720) and s == 2.0
    try:
        eyes.fit_size(0, 10)
        raise AssertionError("empty size must raise")
    except ValueError:
        pass


def test_bgra_to_rgb():
    assert eyes.bgra_to_rgb(bytes([1, 2, 3, 255, 4, 5, 6, 255])) == bytes([3, 2, 1, 6, 5, 4])


def test_png_roundtrip():
    w, h = 3, 2
    rgb = bytes(range(w * h * 3))
    png = eyes.png_bytes(rgb, w, h)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", png[16:24]) == (w, h)
    idat_len = struct.unpack(">I", png[33:37])[0]
    raw = zlib.decompress(png[41:41 + idat_len])
    rows = [raw[i * (w * 3 + 1):(i + 1) * (w * 3 + 1)] for i in range(h)]
    assert all(r[0] == 0 for r in rows)
    assert b"".join(r[1:] for r in rows) == rgb


def test_hash():
    assert eyes.frame_hash(b"abc") == eyes.frame_hash(b"abc")
    assert eyes.frame_hash(b"abc") != eyes.frame_hash(b"abd")


def test_capture_off_windows():
    if sys.platform != "win32":
        assert eyes.capture("")["ok"] is False


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
