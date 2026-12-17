"""Recipes: a run that worked becomes a Ducky workflow you can re-run with no model call.

Each step replays through handmouse.agent_step, so modes, the ladder and confirmations still
apply. Typed text is never stored: a 'type' step keeps an empty text for the person to fill.
"""

from __future__ import annotations

COL = 300


def step_config(step: dict) -> dict:
    target = step.get("target") or ""
    if step.get("rung") == "element" and step.get("name"):
        role = str(step.get("role") or "").lower()
        target = f"{step['name']} {role}".strip()
    return {"intent": step.get("intent") or ("press" if step.get("keys") else "click"), "target": target,
            "keys": step.get("keys") or "", "text": "", "window": ""}


def step_label(cfg: dict) -> str:
    what = cfg["keys"] if cfg["intent"] == "press" else cfg["target"]
    label = f"{cfg['intent'].replace('_', ' ')} {what}".strip()
    return (label + " (fill text)" if cfg["intent"] == "type" else label)[:60]


def run_to_graph(steps: list[dict]) -> dict:
    """Recorded steps -> {nodes, edges}: start.chat -> one handmouse.agent_step each -> pipeline.finish."""
    nodes = [{"id": "start", "type": "start.chat", "x": 0, "y": 0, "config": {}}]
    edges = []
    prev = "start"
    for i, st in enumerate(steps or [], 1):
        cfg = step_config(st)
        nid = f"step{i}"
        nodes.append({"id": nid, "type": "handmouse.agent_step", "x": COL * i, "y": 0, "config": cfg,
                      "label": step_label(cfg)})
        edges.append({"source": prev, "target": nid, "kind": "main"})
        prev = nid
    nodes.append({"id": "finish", "type": "pipeline.finish", "x": COL * (len(steps or []) + 1), "y": 0, "config": {}})
    edges.append({"source": prev, "target": "finish", "kind": "main"})
    return {"nodes": nodes, "edges": edges}
