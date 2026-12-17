"""Offline checks for backend/agent/input_win.py planners. Run: python tests/test_agent_input.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import input_win as iw  # noqa: E402

VS = (0, 0, 1921, 1081)  # w-1 / h-1 = 1920 / 1080


def test_abs_xy_corners_and_clamp():
    assert iw.abs_xy(0, 0, VS) == (0, 0)
    assert iw.abs_xy(1920, 1080, VS) == (65535, 65535)
    assert iw.abs_xy(-50, 99999, VS) == (0, 65535)
    assert iw.abs_xy(-1920, 0, (-1920, 0, 3841, 1081)) == (0, 0)  # monitor left of the primary


def test_chord_order():
    assert iw.plan_chord([0x11, 0x10, 0x54]) == [
        ("key", 0x11, False), ("key", 0x10, False), ("key", 0x54, False),
        ("key", 0x54, True), ("key", 0x10, True), ("key", 0x11, True)]


def test_text_unicode_and_newline():
    groups = iw.plan_text("a\n😀")
    assert groups[0] == [("uni", ord("a"), False), ("uni", ord("a"), True)]
    assert groups[1] == iw.plan_chord([iw.VK_RETURN])
    assert len(groups[2]) == 4  # surrogate pair: two units down, two up


def test_click_double_and_held_tracking():
    recs = iw.plan_click(10, 10, VS, "right", 2)
    assert recs[0][0] == "mouse" and recs[0][1] & iw.M_ABS
    assert sum(1 for r in recs if r[1] == iw.BUTTONS["right"][0]) == 2
    held = set()
    iw.track(recs, held)
    assert held == set()  # every press was let go


def test_release_after_partial_send():
    held = set()
    iw.track([("key", 0x11, False), ("mouse", iw.BUTTONS["left"][0], 0, 0, 0)], held)
    assert held == {("key", 0x11), ("button", "left")}
    rel = iw.release_records(held)
    assert ("key", 0x11, True) in rel and ("mouse", iw.BUTTONS["left"][1], 0, 0, 0) in rel


def test_scroll_down_is_negative_wheel():
    assert iw.plan_scroll(5, 5, 3, VS)[1] == ("mouse", iw.M_WHEEL, 0, 0, -360)


def test_bad_button():
    try:
        iw.plan_click(0, 0, VS, "side")
        raise AssertionError("must raise")
    except ValueError:
        pass


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
