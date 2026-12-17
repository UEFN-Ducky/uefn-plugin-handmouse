"""Offline checks for backend/agent/voice.py (pure parts). Run: python tests/test_agent_voice.py"""

import io
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import voice  # noqa: E402

POINTED = {"x": 1830, "y": 64, "window": "Unreal Editor", "element": {"role": "Button", "name": "Build Verse"}}


def test_wav_header():
    data = voice.wav_bytes(b"\x00\x01" * 1600)
    with wave.open(io.BytesIO(data)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 16000, 1600)


def test_describe_pointed():
    assert voice.describe_pointed(POINTED) == "pointing at Button 'Build Verse' in window 'Unreal Editor' at screen (1830,64)"
    assert voice.describe_pointed({"x": 5, "y": 6, "window": "", "element": None}) == "pointing at screen (5,6)"
    assert voice.describe_pointed(None) == ""


def test_compose_message_keeps_words_and_adds_target():
    msg = voice.compose_message("  click   that ", POINTED)
    assert msg.startswith("click that\n\n[Hand Mouse]") and "Build Verse" in msg
    assert voice.compose_message("hello", None) == "hello"


def test_listener_talk_gesture_and_states():
    seen, got = [], []
    hold = {"on": False}
    lst = voice.Listener([0x11], lambda pcm, p: got.append(pcm), held=lambda: hold["on"], on_state=seen.append)
    up = lambda vk: 0  # no key pressed
    assert lst.state == "ready" and not lst._down(up)
    hold["on"] = True  # a 'talk' hand gesture is held
    assert lst._down(up)
    lst._set("sending")
    lst._send(b"pcm", {})
    assert got == [b"pcm"] and lst.state == "ready" and seen == ["sending", "ready"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
