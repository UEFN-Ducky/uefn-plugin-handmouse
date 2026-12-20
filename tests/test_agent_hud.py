"""Offline checks for backend/agent/hud.py and the bar's own drawing logic (hud_src). Run: python tests/test_agent_hud.py"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import hud  # noqa: E402
import hud_src  # noqa: E402


def board():
    return hud.Board(Path(tempfile.mkdtemp(prefix="hm-hud-")))


def test_states_reach_the_file():
    b = board()
    b.set("ready")
    b.set("acting", line="Clicking Build Verse", target="Build Verse", point=[10, 20], box=[0, 0, 20, 40])
    snap = json.loads(b.path.read_text(encoding="utf-8"))
    assert snap["state"] == "acting" and snap["base"] == "ready" and snap["point"] == [10, 20]
    assert b.active()


def test_ready_keeps_one_steady_line():
    b = board()
    b.ready_line = "Just talk"
    b.set("ready")
    assert b.snapshot()["line"] == "Just talk"
    b.set("thinking", line="Working on it")
    b.view["t"] -= 1000  # the passing state expires back to ready: the same line, no flicker
    assert b.snapshot()["state"] == "ready" and b.snapshot()["line"] == "Just talk"


def test_passing_state_falls_back_to_the_base():
    b = board()
    b.set("ready")
    b.set("stopped", line="Stopped (Esc twice)")
    assert b.snapshot()["state"] == "stopped"
    assert b.snapshot(now=b.view["t"] + hud.EXPIRE_S["stopped"] + 1)["state"] == "ready"


def test_unknown_state_is_refused():
    try:
        board().set("dancing")
    except ValueError:
        return
    raise AssertionError("unknown state accepted")


def test_transcript_joins_one_reply_and_keeps_turns():
    b = board()
    b.say("you", "open the build menu")
    b.say("ducky", "On it.")
    b.say("ducky", "Building Verse now.")
    b.say("you", "thanks")
    t = b.snapshot()["transcript"]
    assert [r["who"] for r in t] == ["you", "ducky", "you"]
    assert t[1]["text"] == "On it. Building Verse now."


def test_marks_expire_and_clear():
    b = board()
    b.mark("point", [5, 6, 0, 0], "Here", ttl=1)
    assert len(b.snapshot()["marks"]) == 1
    assert b.snapshot(now=b.marks[0]["until"] + 1)["marks"] == []
    b.mark("box", [1, 2, 3, 4], "", ttl=30)
    b.clear_marks()
    assert b.snapshot()["marks"] == []


def test_level_only_while_listening():
    b = board()
    b.set("listening")
    b.set_level(0.7)
    assert b.snapshot()["level"] == 0.7
    b.set("thinking")
    assert b.snapshot()["level"] == 0.0


def test_double_esc_within_a_second():
    d = hud.DoubleEsc()
    assert not d.step(True, 0.0)  # first press
    assert not d.step(True, 0.1)  # still held: not a new press
    assert not d.step(False, 0.2)
    assert d.step(True, 0.5)  # second press in time
    e = hud.DoubleEsc()
    e.step(True, 0.0)
    e.step(False, 0.1)
    assert not e.step(True, 1.5)  # too slow: this starts a new pair


def test_bar_process_never_gets_duckys_tcl():
    import os
    os.environ["TCL_LIBRARY"] = "C:/ducky/_tcl_data"
    try:
        env = hud.child_env()
    finally:
        del os.environ["TCL_LIBRARY"]
    assert "TCL_LIBRARY" not in env and env["PYTHONIOENCODING"] == "utf-8"


def test_speeds():
    assert hud.speed("fast")["glide_s"] < hud.speed("balanced")["glide_s"] < hud.speed("deliberate")["glide_s"]
    assert hud.speed("nonsense") == hud.SPEEDS["balanced"]


def test_bar_drawing_logic():
    ns = {"__name__": "hud_check"}
    exec(compile(hud_src.HUD, "hud_main", "exec"), ns)
    ns["selftest"]()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
