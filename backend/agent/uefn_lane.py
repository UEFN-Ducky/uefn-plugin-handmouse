"""The first rung: in UEFN a real Ducky tool beats any click.

Each row maps what the person asked for to a Ducky tool. Unknown requests fall through
to UI elements. Only tools that exist in Ducky go here; add rows as they prove useful.
"""

from __future__ import annotations

import re

ROWS = [
    (r"\b(build|compile|rebuild)\b.*\bverse\b|\bverse\b.*\b(build|compile)", "workspace_compile_verse", {}),
    (r"\b(popup|pop-up|dialog|modal)s?\b", "uefn_popups", {}),
    (r"\b(screenshot|capture|picture)\b.*\b(uefn|editor|viewport)\b", "uefn_window_capture", {}),
]
_RX = [(re.compile(p, re.I), tool, args) for p, tool, args in ROWS]


def route(intent: str = "", target: str = "") -> dict | None:
    """{'tool': name, 'arguments': {...}} for a request a Ducky tool handles, else None."""
    blob = f"{intent or ''} {target or ''}".strip()
    if not blob:
        return None
    for rx, tool, args in _RX:
        if rx.search(blob):
            return {"tool": tool, "arguments": dict(args)}
    return None
