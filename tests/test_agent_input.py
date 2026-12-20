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


def test_post_click_double_needs_class_style():
    down, up, dbl, mk = iw.POST_BUTTONS["left"]
    lp = (20 << 16) | 10
    assert iw.plan_post_click(10, 20, "left", 2, dbl_ok=True) == [
        (iw.WM_MOUSEMOVE, 0, lp), (down, mk, lp), (up, 0, lp), (dbl, mk, lp), (up, 0, lp)]
    assert [m for m, _, _ in iw.plan_post_click(10, 20, "left", 2, dbl_ok=False)].count(down) == 2
    assert iw.plan_post_click(-5, 0)[0][2] == 0xFFFB  # negative client x keeps 16 bits


def test_post_scroll_and_text():
    assert iw.plan_post_scroll(100, 200, 3) == [(iw.WM_MOUSEWHEEL, ((-360) & 0xFFFF) << 16, (200 << 16) | 100)]
    groups = iw.plan_post_text("a\n😀")
    assert groups[0] == [(iw.WM_CHAR, ord("a"), 1)]
    assert [m for m, _, _ in groups[1]] == [iw.WM_KEYDOWN, iw.WM_CHAR, iw.WM_KEYUP]
    assert len(groups[2]) == 2  # surrogate pair


def test_own_cursor_never_touches_the_real_mouse():
    import act

    class Hands:
        TYPE_PAUSE_S = 0
        plan_post_text = staticmethod(iw.plan_post_text)

        def __init__(self, hit=55):
            self.hit, self.calls = hit, []

        def send(self, recs):
            raise AssertionError("real mouse used")

        def virtual_screen(self):
            return VS

        def post_click(self, x, y, top, button="left", count=1):
            self.calls.append(("click", x, y, top, button, count))
            return self.hit

        def post_scroll(self, x, y, n, top):
            self.calls.append(("scroll", n))
            return bool(self.hit)

        def post_text(self, hwnd, text, stop, pace):
            self.calls.append(("text", hwnd, text))
            return len(iw.plan_post_text(text))

        def focus_of(self, hwnd):
            return hwnd + 1

    class Dpi:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    run = dict(hwnd=7, call_tool=None, uia=None, parse_keys=None, stop=None, dpi=Dpi)
    h = Hands()
    out = act.execute({"rung": "input", "intent": "double_click", "at": [5, 6], "own_cursor": True, "target": "x"}, iw=h, **run)
    assert out["ok"] and h.calls == [("click", 5, 6, 7, "left", 2)]
    h = Hands()
    assert act.execute({"rung": "input", "intent": "type", "at": [5, 6], "text": "hi", "own_cursor": True, "target": "x"}, iw=h, **run)["ok"]
    assert h.calls[-1] == ("text", 55, "hi")  # into the clicked control
    h = Hands()
    assert act.execute({"rung": "input", "intent": "type", "text": "hi", "own_cursor": True, "target": ""}, iw=h, **run)["ok"]
    assert h.calls == [("text", 8, "hi")]  # no point: the window's focused control
    out = act.execute({"rung": "input", "intent": "click", "at": [5, 6], "own_cursor": True, "target": "x"}, iw=Hands(hit=0), **run)
    assert not out["ok"] and "Own cursor" in out["error"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
