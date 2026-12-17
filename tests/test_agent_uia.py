"""Offline checks for backend/agent/uia.py (pure parts). Run: python tests/test_agent_uia.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import uia  # noqa: E402

ROWS = [
    {"role": "Window", "name": "Editor", "x": 0, "y": 0, "w": 800, "h": 600, "enabled": True, "patterns": []},
    {"role": "Pane", "name": "", "x": 0, "y": 0, "w": 10, "h": 10, "enabled": True, "patterns": []},
    {"role": "Button", "name": "Build Verse", "x": 700, "y": 10, "w": 90, "h": 28, "enabled": True, "patterns": ["Invoke"]},
    {"role": "Button", "name": "Build", "x": 600, "y": 10, "w": 60, "h": 28, "enabled": False, "patterns": ["Invoke"]},
    {"role": "Edit", "name": "Search Assets", "x": 10, "y": 100, "w": 200, "h": 24, "enabled": True, "patterns": ["Value"]},
    {"role": "Edit", "name": "Password", "x": 10, "y": 200, "w": 200, "h": 24, "enabled": True, "password": True},
]


def test_number_drops_unnamed_panes_and_ids_are_sequential():
    els = uia.number(ROWS)
    assert [e["id"] for e in els] == list(range(1, len(els) + 1))
    assert not any(e["role"] == "Pane" and not e["name"] for e in els)


def test_match_named_button():
    el, s = uia.match(uia.number(ROWS), "the Build Verse button")
    assert el["name"] == "Build Verse" and s >= 0.9


def test_match_skips_disabled_and_passwords():
    els = uia.number(ROWS)
    el, _ = uia.match(els, "password field")
    assert el is None or not el.get("password")
    el, _ = uia.match(els, "Build")
    assert el["name"] == "Build Verse"  # the exact 'Build' is disabled


def test_match_field_by_role_word():
    el, _ = uia.match(uia.number(ROWS), "search field")
    assert el["name"] == "Search Assets"


def test_empty_description_matches_nothing():
    assert uia.match(uia.number(ROWS), "") == (None, 0.0)
    assert uia.match(uia.number(ROWS), "the button")[0] is None


def test_password_never_acted_on():
    out = uia.act_on(1, {"name": "Password", "role": "Edit", "password": True}, "set_value", "x")
    assert out["ok"] is False


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
