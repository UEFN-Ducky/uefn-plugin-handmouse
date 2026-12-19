"""Offline checks for the ladder, modes, safety and the UEFN lane. Run: python tests/test_agent_act.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import act  # noqa: E402
import modes  # noqa: E402
import safety  # noqa: E402
import uefn_lane  # noqa: E402
import uia  # noqa: E402

ELS = uia.number([
    {"role": "Button", "name": "Build Verse", "x": 700, "y": 10, "w": 90, "h": 28, "enabled": True, "patterns": ["Invoke"]},
    {"role": "Button", "name": "Play", "x": 600, "y": 10, "w": 60, "h": 28, "enabled": True, "patterns": ["Invoke"]},
    {"role": "Edit", "name": "Search Assets", "x": 10, "y": 100, "w": 200, "h": 24, "enabled": True, "patterns": ["Value"]},
    {"role": "Edit", "name": "Notes", "x": 10, "y": 300, "w": 200, "h": 24, "enabled": True, "patterns": []},
])
LOOK = {"origin": [100, 50], "scale": 2.0, "width": 640, "height": 360, "title": "Editor"}


def plan(**kw):
    return act.plan_action(elements=ELS, look=LOOK, route=uefn_lane.route, match=uia.match, **kw)


def test_bar_words_and_where_the_cursor_goes():
    p = plan(intent="click", target="Play")
    assert act.human(p) == ("Clicking Play", "Play")
    assert act.where(p) == ([630, 24], [600, 10, 60, 28])
    k = plan(intent="press", keys="ctrl+s")
    assert act.human(k) == ("Pressing ctrl+s", "ctrl+s") and act.where(k) == (None, None)
    assert act.human(plan(intent="click", target="build verse"))[0] == "Running compile verse"


def test_tool_rung_beats_clicking():
    p = plan(intent="click", target="build verse button")
    assert p["rung"] == "tool" and p["tool"] == "workspace_compile_verse"
    assert plan(intent="do", target="dismiss the popup")["tool"] == "uefn_popups"


def test_element_rung():
    p = plan(intent="click", target="Play button")
    assert p["rung"] == "element" and p["verb"] == "invoke" and p["element"]["name"] == "Play"
    p = plan(intent="type", target="search field", text="rock")
    assert p["rung"] == "element" and p["verb"] == "set_value"


def test_field_without_value_pattern_falls_to_input_on_it():
    p = plan(intent="type", target="Notes field", text="hi")
    assert p["rung"] == "input" and p["at"] == [110, 312]


def test_right_click_element_uses_input_at_center():
    p = plan(intent="right_click", target="Play button")
    assert p["rung"] == "input" and p["at"] == [630, 24]


def test_pixel_maps_image_to_screen_and_stays_inside():
    p = plan(intent="click", x=10, y=20)
    assert p["rung"] == "input" and p["at"] == [120, 90]
    assert plan(intent="click", x=9999, y=1)["ok"] is False


def test_pixel_needs_a_look():
    p = act.plan_action(intent="click", x=5, y=5, elements=[], look=None, route=uefn_lane.route, match=uia.match)
    assert p["ok"] is False and "Look first" in p["error"]


def test_press_and_bad_intent():
    assert plan(keys="ctrl+s")["rung"] == "input"
    assert plan(intent="dance")["ok"] is False
    assert plan(intent="click", target="nothing like it at all")["ok"] is False


def test_modes():
    assert not modes.allows("rehearse", "tool")
    assert modes.allows("assist", "element") and not modes.allows("assist", "input")
    assert modes.allows("drive", "input")
    assert modes.check_switch("drive", False) is not None
    assert modes.check_switch("drive", True) is None
    assert modes.check_switch("warp", True) is not None


def test_safety():
    assert safety.needs_confirmation("click", "Publish button")
    assert safety.needs_confirmation("click", "Delete asset")
    assert safety.needs_confirmation("type", "terminal", "rm -rf build")
    assert safety.needs_confirmation("press", keys="shift+delete")
    assert safety.needs_confirmation("do", tool="delete_asset")
    assert safety.needs_confirmation("click", "Play button") is None
    assert safety.needs_confirmation("type", "search field", "rock") is None
    assert safety.needs_confirmation("do", tool="workspace_compile_verse") is None


def test_describe():
    assert act.describe(plan(intent="click", target="Play button")) == "invoke Button 'Play'"
    assert act.describe(plan(keys="ctrl+s")) == "press ctrl+s"
    assert act.describe(plan(intent="click", x=10, y=20)) == "click at 120,90"


def test_agent_settings_keep_only_known_keys_and_valid_values():
    assert modes.clean_prefs({"allow_drive": True, "talk_key": "f8", "voice": " Aria "}) == (
        {"allow_drive": True, "talk_key": "f8", "voice": "Aria"}, None)
    assert modes.clean_prefs(None) == ({}, None)
    for bad in ({"allow_drive": "yes"}, {"talk_key": "ctrl+x"}, {"theme": "dark"}, {"voice": "x" * 101}):
        out, why = modes.clean_prefs(bad)
        assert out == {} and why, bad
    assert set(modes.CHOICES) <= set(modes.PREFS)
    assert all(modes.PREFS[k] in v for k, v in modes.CHOICES.items())  # every default is a valid pick


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
