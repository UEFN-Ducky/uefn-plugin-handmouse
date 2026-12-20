"""Offline checks for backend/agent/speech.py (pure parts). Run: python tests/test_agent_speech.py"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import speech  # noqa: E402


def test_clean_drops_whisper_marks():
    assert speech.clean(" Open the Verse file.\n") == "Open the Verse file."
    assert speech.clean("[BLANK_AUDIO]") == ""
    assert speech.clean("(music) click play") == "click play"


def test_multipart_carries_the_wav_and_fields():
    body = speech.multipart("bd", b"RIFFxxxxWAVE", {"response_format": "json"})
    assert body.startswith(b"--bd\r\n") and body.endswith(b"\r\n--bd--\r\n")
    assert b'name="response_format"\r\n\r\njson' in body and b"RIFFxxxxWAVE" in body


def test_not_ready_until_server_and_model_are_there():
    root = Path(tempfile.mkdtemp(prefix="hm-speech-"))
    assert not speech.ready(root)
    for n in speech.NEED:
        (root / n).write_bytes(b"x")
    (root / speech.MODEL).write_bytes(b"short")
    assert not speech.ready(root)  # a cut-off model download never counts
    assert speech.SETUP_MB == 68


def test_warmup_clip_is_16k_mono_speech():
    import wave
    with wave.open(str(speech.WARMUP), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
        assert 0.5 < w.getnframes() / 16000 < 3.0


def test_a_cold_server_gets_the_long_cut_a_warm_one_the_short():
    assert speech.WARM_S > speech.TURN_S >= 20


def test_threads_leave_the_pc_room():
    assert 2 <= speech.threads() <= 4


def test_server_refuses_to_start_without_setup():
    s = speech.Server(Path(tempfile.mkdtemp(prefix="hm-speech-")))
    try:
        s.start()
        raise AssertionError("started without files")
    except RuntimeError as exc:
        assert "set up" in str(exc)



if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
