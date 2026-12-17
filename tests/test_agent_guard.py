"""Offline checks for backend/agent/guard_win.py and its use in act.execute. Run: python tests/test_agent_guard.py"""

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import act  # noqa: E402
import guard_win  # noqa: E402
import input_win  # noqa: E402


def test_took_over():
    assert not guard_win.took_over((100, 100), (105, 95))
    assert guard_win.took_over((100, 100), (130, 100))
    assert not guard_win.took_over((100, 100), None)  # agent is moving: no judgement
    assert not guard_win.took_over(None, (1, 1))


def test_panic_key_names():
    g = guard_win.Guard(threading.Event(), "pause")
    assert g.vk == 0x13
    assert guard_win.Guard(threading.Event(), "nonsense").vk == 0x7B  # falls back to F12


class FakeIW:
    """input_win planners, with send() recorded instead of posted."""

    def __init__(self):
        self.sent = []
        for name in ("plan_click", "plan_scroll", "plan_chord", "plan_text", "abs_xy"):
            setattr(self, name, getattr(input_win, name))

    def virtual_screen(self):
        return (0, 0, 1921, 1081)

    def send(self, recs):
        self.sent.append(recs)
        return len(recs)

    def type_text(self, text, stop):
        return len(input_win.plan_text(text))


class RecGuard:
    def __init__(self):
        self.calls = []

    def moving(self):
        self.calls.append("moving")

    def expect(self, x, y):
        self.calls.append(("expect", x, y))


class NoDpi:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def run(plan, guard):
    return act.execute(plan, hwnd=0, call_tool=None, uia=None, iw=FakeIW(), parse_keys=lambda k: [0x11, 0x53],
                       stop=threading.Event(), dpi=NoDpi, guard=guard)


def test_guard_told_before_and_after_each_agent_move():
    g = RecGuard()
    out = run({"rung": "input", "intent": "click", "at": [50, 60], "target": "x"}, g)
    assert out["ok"] and g.calls == ["moving", ("expect", 50, 60)]


def test_scroll_needs_a_number():
    out = run({"rung": "input", "intent": "scroll", "text": "lots", "target": ""}, RecGuard())
    assert out["ok"] is False


def test_press_never_moves_the_cursor():
    g = RecGuard()
    assert run({"rung": "input", "intent": "press", "keys": "ctrl+s"}, g)["ok"] and g.calls == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
