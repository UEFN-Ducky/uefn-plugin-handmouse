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
    assert voice.compose_message("hello", None).startswith("hello\n\n")
    assert "ducky_ask_user" in msg and "ducky_ask_user" in voice.compose_message("hello", None)  # never a card


def test_silence_and_whisper_noise_are_dropped():
    import struct
    quiet, loud = bytes(voice.RATE * 2), struct.pack("<h", 6000) * voice.RATE
    assert voice.peak_level(quiet) < voice.SILENT < voice.peak_level(quiet + loud)
    for w in ("you", " You. ", "Thank you.", "...", "", "Thanks for watching!"):
        assert voice.is_noise(w), w
    assert not voice.is_noise("open the build menu") and not voice.is_noise("thank you, now build verse")
    soft = struct.pack("<h", 500) * 100
    assert struct.unpack("<h", voice.boost(soft)[:2])[0] == 8000  # raised, capped at GAIN_MAX
    louder = struct.pack("<h", 25000) * 100
    assert voice.boost(louder) == louder  # already loud: untouched
    v = voice.Vad()
    assert v.threshold() < 0.03  # a quiet mic (speech ~0.03) still starts a turn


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


def _old_app(installed: bool, cloud: dict, offline: dict | None = None):
    """An app whose transcribe_audio is OpenAI only, and a Ducky-Backend with offline Whisper."""
    calls = []

    def transcribe(audio, mime):
        calls.append("openai")
        return cloud

    def panel(name, args, timeout):
        calls.append(name.replace("voice_whisper_", ""))
        if name == "voice_whisper_installed":
            return installed
        if name == "voice_whisper_install":
            return {"ok": True}
        return offline or {"ok": True, "text": "offline words"}

    return transcribe, panel, calls


def test_hear_uses_the_apps_own_engine_choice():
    new_app = lambda audio, mime, setup_offline: {"ok": True, "text": "app", "setup": setup_offline}
    assert voice.hear("AA", new_app, None) == {"ok": True, "text": "app", "setup": True}


def test_hear_on_an_old_app_prefers_installed_offline_speech():
    t, p, calls = _old_app(True, {"ok": False, "error": "401"})
    assert voice.hear("AA", t, p)["text"] == "offline words" and calls == ["installed", "transcribe"]


def test_hear_on_an_old_app_uses_openai_before_any_download():
    t, p, calls = _old_app(False, {"ok": True, "text": "cloud"})
    assert voice.hear("AA", t, p)["text"] == "cloud" and calls == ["installed", "openai"]


def test_hear_sets_up_offline_speech_when_openai_fails():
    t, p, calls = _old_app(False, {"ok": False, "error": "expired key"})
    notes = []
    assert voice.hear("AA", t, p, notes.append)["text"] == "offline words"
    assert calls == ["installed", "openai", "installed", "install", "transcribe"] and notes


def test_hear_never_downloads_again_when_offline_speech_is_broken():
    t, p, calls = _old_app(True, {"ok": False, "error": "expired key"}, {"ok": False, "error": "server died"})
    out = voice.hear("AA", t, p)
    assert out == {"ok": False, "error": "server died · expired key"} and "install" not in calls


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
