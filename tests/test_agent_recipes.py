"""Offline checks for backend/agent/recipes.py. Run: python tests/test_agent_recipes.py"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "agent"))
import recipes  # noqa: E402

STEPS = [
    {"rung": "tool", "intent": "do", "target": "build my verse", "tool": "workspace_compile_verse", "arguments": {}},
    {"rung": "element", "intent": "type", "target": "search", "role": "Edit", "name": "Search Assets"},
    {"rung": "input", "intent": "press", "keys": "enter", "target": ""},
]


def test_graph_chain():
    g = recipes.run_to_graph(STEPS)
    types = [n["type"] for n in g["nodes"]]
    assert types == ["start.chat"] + ["handmouse.agent_step"] * 3 + ["pipeline.finish"]
    assert [(e["source"], e["target"]) for e in g["edges"]] == [
        ("start", "step1"), ("step1", "step2"), ("step2", "step3"), ("step3", "finish")]


def test_configs_and_labels():
    g = recipes.run_to_graph(STEPS)
    s1, s2, s3 = g["nodes"][1:4]
    assert s1["config"]["target"] == "build my verse" and s1["config"]["intent"] == "do"
    assert s2["config"]["target"] == "Search Assets edit" and s2["config"]["text"] == ""
    assert s2["label"].endswith("(fill text)")
    assert s3["config"]["keys"] == "enter" and s3["label"] == "press enter"


def test_no_typed_text_or_pixels_leak():
    leaky = STEPS + [{"rung": "input", "intent": "type", "target": "", "text": "my secret", "at": [5, 5]}]
    blob = json.dumps(recipes.run_to_graph(leaky))
    assert "my secret" not in blob and '"at"' not in blob


def test_empty_run():
    g = recipes.run_to_graph([])
    assert [n["type"] for n in g["nodes"]] == ["start.chat", "pipeline.finish"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
