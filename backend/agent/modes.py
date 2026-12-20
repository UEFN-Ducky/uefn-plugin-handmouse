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
        return "Drive mode is off. Turn on 'Allow Drive mode' in the agent's Settings first."
    return None


# The agent's own settings (the Agent view's Settings card): key -> default, and the choices
# a pick may take (None = any value of the default's type).
PREFS = {"panic_key": "F12", "talk_key": "ctrl+alt+space", "allow_drive": False, "action_speed": "balanced",
         "talk_mode": "hands_free", "talk_back": True, "show_bar": True, "voice": "", "own_cursor": True,
         "listen_on": False, "mic": "", "bar_off": False}
CHOICES = {"panic_key": ("F12", "PAUSE", "END"), "talk_key": ("ctrl+alt+space", "ctrl+shift+space", "f8"),
           "action_speed": ("deliberate", "balanced", "fast"), "talk_mode": ("push", "hands_free")}


def clean_prefs(patch) -> tuple[dict, str | None]:
    """(the known keys of patch with valid values, the first refusal or None)."""
    out: dict = {}
    for key, value in (patch or {}).items() if isinstance(patch, dict) else ():
        if key not in PREFS:
            return {}, f"Unknown setting {key!r}."
        want = type(PREFS[key])
        if want is bool:
            if not isinstance(value, bool):
                return {}, f"{key} is on or off."
        elif not isinstance(value, str) or len(value) > 100:
            return {}, f"{key} is a short text."
        elif key in CHOICES and value not in CHOICES[key]:
            return {}, f"{key} is one of: {', '.join(CHOICES[key])}."
        out[key] = value.strip() if isinstance(value, str) else value
    return out, None
