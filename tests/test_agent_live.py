"""Offline checks for backend/agent/live.py and the hands-free voice detector. Run: python tests/test_agent_live.py"""

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import live  # noqa: E402
import voice  # noqa: E402


def test_stop_phrases():
    for said in ("stop", "Stop.", "okay stop it", "please cancel that", "abort now!"):
        assert live.is_stop(said), said
    for said in ("stop the music in my game", "don't stop", "build verse"):
        assert not live.is_stop(said), said


def test_plain_keeps_words_only():
    md = "## Done\nI **built** `Verse` and [the log](file:x.txt).\n```py\nprint(1)\n```\n| a | b |\n> [!NOTE] x\n- one step"
    assert live.plain(md) == "Done I built Verse and the log. one step"


def test_sentences_wait_for_the_end():
    sents, rest = live.pull_sentences("Building Verse now. It takes a")
    assert sents == ["Building Verse now."] and rest == "It takes a"
    assert live.pull_sentences("It takes a moment", force=True) == (["It takes a moment"], "")


def test_tool_lines():
    assert live.tool_line("workspace_compile_verse") == "Building Verse."
    assert live.tool_line("handmouse_agent_act") == ""  # the bar shows actions
    assert live.tool_line("ducky_plan_update_node") == ""
    assert live.tool_line("workspace_search") == "Using search."


def test_question_cards_are_spoken_and_voices_route():
    card = {"role": "tool", "name": "mcp__uefn__ducky_ask_user", "ts": 9,
            "content": '{"questions": [{"id": "a", "prompt": "Close the \\"overlay\\"?"}]}'}
    assert live.asked(card) == 'Close the "overlay"?'
    assert live.asked({"role": "tool", "name": "ducky_ask_user"}) == live.ASK_FALLBACK
    assert live.asked({"role": "tool", "name": "workspace_search"}) is None
    f = live.Follower()
    f.start([])
    assert f.step([card]) == [("ask", 'Close the "overlay"?')]
    seen = []
    assert live.synth(lambda t, v: seen.append((t, v)) or {"ok": True}, "hi", "Microsoft Aria")["ok"]
    assert seen == [("hi", "Microsoft Aria")]  # a Windows voice name goes to Windows speech


def test_follower_reads_only_new_words_and_steps():
    f = live.Follower()
    old = [{"role": "user", "content": "hi", "ts": 1}, {"role": "assistant", "content": "Hello there.", "ts": 2}]
    f.start(old)
    assert f.step(old) == []
    rows = old + [{"role": "user", "content": "build", "ts": 3},
                  {"role": "assistant", "content": "On it. Building", "ts": 4}]
    assert f.step(rows) == [("say", "On it.")]
    rows[-1] = {"role": "assistant", "content": "On it. Building now.", "ts": 4}
    rows.append({"role": "tool", "name": "workspace_compile_verse", "status": "running", "ts": 5})
    assert f.step(rows) == [("say", "Building now."), ("tool", "Building Verse.")]
    assert f.step(rows) == []


def test_recent_pairs_for_the_voice_lane():
    rows = [{"role": "user", "content": "a"}, {"role": "tool", "name": "x"}, {"role": "assistant", "content": "**b**"}]
    assert live.recent_pairs(rows) == [("user", "a"), ("assistant", "b")]


def test_speaker_never_blocks_on_a_failed_voice():
    said = []
    sp = live.Speaker(lambda text, v: {"ok": False}, lambda on, line: said.append(on))
    sp.say("hello")
    import time
    time.sleep(0.2)
    assert said == [] and not sp.busy  # nothing played, nothing stuck


def tone(level, n=1600):
    amp = int(level * 4000)
    return struct.pack("<%dh" % n, *([amp, -amp] * (n // 2)))


def test_rms_level():
    assert voice.rms_level(b"") == 0.0
    assert abs(voice.rms_level(tone(0.5)) - 0.5) < 0.01


def test_vad_cuts_a_turn():
    v = voice.Vad()
    t = 0.0
    for _ in range(20):  # a quiet room
        assert v.step(0.01, t) is None
        t += 0.1
    events = []
    for _ in range(10):  # one second of speech
        events.append(v.step(0.4, t))
        t += 0.1
    for _ in range(12):  # then quiet
        events.append(v.step(0.01, t))
        t += 0.1
    assert events.count("start") == 1 and events.count("end") == 1


def test_vad_drops_a_click():
    v = voice.Vad()
    events = [v.step(0.5, 0.0), v.step(0.5, 0.2)] + [v.step(0.0, 0.3 + i * 0.1) for i in range(10)]
    assert "end" not in events and "drop" in events


def test_vad_ends_over_a_hum():
    v = voice.Vad()
    t, events = 0.0, []
    for _ in range(10):  # speech at 0.2
        events.append(v.step(0.2, t))
        t += 0.1
    for _ in range(12):  # a fan at 0.03: above the room threshold, far under the speech
        events.append(v.step(0.03, t))
        t += 0.1
    assert events.count("start") == 1 and events.count("end") == 1


def test_level_meter_writes_are_throttled():
    import hud
    import tempfile
    b = hud.Board(Path(tempfile.mkdtemp(prefix="hm-hud-")))
    b.set("listening")
    writes = []
    b.write = lambda: writes.append(1) or {}
    for i in range(20):  # 20 chunks in a burst
        b.set_level(0.1 + i * 0.02)
    assert len(writes) <= 2


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
