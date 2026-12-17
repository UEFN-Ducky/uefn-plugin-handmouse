"""Reversibility check: the agent asks the person only before what can't be undone."""

from __future__ import annotations

import re

# (pattern over "intent target text keys", reason). Word stems catch publish/published/publishing.
IRREVERSIBLE = [
    (r"\bpublish", "publishes it"),
    (r"\b(delete|remove|erase|trash|discard|uninstall|wipe)", "deletes something"),
    (r"\b(send|post|submit|reply|tweet|share)\b", "sends or posts outside this PC"),
    (r"\b(buy|pay|purchase|checkout|order|subscribe|donate)", "spends money"),
    (r"\b(password|passcode|credential|2fa|otp|sign ?in|log ?in)\b", "enters credentials"),
    (r"\b(rm\s+-\w*r|rmdir\s+/s|del\s+/[sq]|format\s+[a-z]:|remove-item\b.*-recurse|drop\s+(table|database)"
     r"|git\s+push\s+(-f|--force)|git\s+reset\s+--hard|shutdown\b|reg\s+delete)", "runs a destructive command"),
    (r"\bshift\+(delete|del)\b", "deletes permanently"),
    (r"\balt\+f4\b", "closes the app (unsaved work is lost)"),
]
_RX = [(re.compile(p, re.I), why) for p, why in IRREVERSIBLE]

# Ducky tools that change things for good: confirm even when the words look harmless
TOOLS_NEED_CONFIRM = {"ducky_publish_private_version", "delete_asset", "delete_actors", "delete_project_folder"}


def needs_confirmation(intent: str = "", target: str = "", text: str = "", keys: str = "", tool: str = "") -> str | None:
    """The reason to ask first, or None when the action can be undone."""
    if tool in TOOLS_NEED_CONFIRM:
        return f"{tool} can't be undone"
    blob = " ".join(str(x or "") for x in (intent, target, text, keys))
    for rx, why in _RX:
        if rx.search(blob):
            return why
    return None
