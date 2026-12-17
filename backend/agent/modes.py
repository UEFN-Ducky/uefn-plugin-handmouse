"""Agent modes. Rehearse is the default: plan and show, never act."""

from __future__ import annotations

MODES = ("rehearse", "assist", "drive")
MODE_KEY = "agent.local.mode"  # per PC: listed under data_local, never synced
RUNGS = ("tool", "element", "input")  # input = real mouse / keyboard

# which rungs may really run in each mode (rehearse runs none)
ALLOWED = {"rehearse": (), "assist": ("tool", "element"), "drive": RUNGS}


def current_mode(data) -> str:
    doc = data.get(MODE_KEY) or {}
    mode = str(doc.get("mode") or "rehearse") if isinstance(doc, dict) else "rehearse"
    return mode if mode in MODES else "rehearse"


def allows(mode: str, rung: str) -> bool:
    return rung in ALLOWED.get(mode, ())


def why_not(mode: str, rung: str) -> str:
    if mode == "rehearse":
        return "Rehearse mode: shown, not done. Switch to Assist or Drive to act."
    if rung == "input":
        return "This needs the real mouse or keyboard: Drive mode (Assist never moves the pointer)."
    return f"{mode} mode does not allow {rung} actions."


def check_switch(mode: str, allow_drive: bool) -> str | None:
    """None when the switch is fine, else the reason it is refused."""
    if mode not in MODES:
        return f"Mode is one of: {', '.join(MODES)}."
    if mode == "drive" and not allow_drive:
        return "Drive mode is off. Turn on 'Allow Drive mode' in Settings → Hand Mouse agent first."
    return None
