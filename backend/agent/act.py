"""The resolution ladder: the agent names what to do to what; this finds how.

plan_action() is pure (testable anywhere): request + what the agent last saw -> one plan.
execute() carries a plan out with the real tools, UI Automation or input.
"""

from __future__ import annotations

INTENTS = ("click", "double_click", "right_click", "type", "press", "scroll", "focus", "do")
UIA_VERB = {"click": "invoke", "type": "set_value", "focus": "focus"}
MIN_SCORE = 0.6


def _center(el: dict) -> tuple[float, float]:
    return el.get("x", 0) + el.get("w", 0) / 2, el.get("y", 0) + el.get("h", 0) / 2


def _inside(px: float, py: float, look: dict) -> bool:
    ox, oy = (look.get("origin") or [0, 0])[:2]
    s = float(look.get("scale") or 1)
    return ox <= px <= ox + look.get("width", 0) * s and oy <= py <= oy + look.get("height", 0) * s


def plan_action(intent: str = "", target: str = "", text: str = "", keys: str = "", x: float = -1, y: float = -1,
                elements: list | None = None, look: dict | None = None, route=None, match=None) -> dict:
    """-> {ok, rung: tool|element|input, ...} or {ok: False, error}. x, y are pixels of the last look image."""
    intent = str(intent or "").strip().lower().replace(" ", "_") or ("press" if keys else "")
    if intent not in INTENTS:
        return {"ok": False, "error": f"intent is one of: {', '.join(INTENTS)}."}
    target = str(target or "").strip()

    # 1. a real tool
    if route is not None:
        hit = route(intent, target)
        if hit:
            return {"ok": True, "rung": "tool", "intent": intent, "target": target, **hit}
    if intent == "do":
        return {"ok": False, "error": f"No Ducky tool handles {target!r}. Say what to click or type instead."}

    # keys with no target: straight to the keyboard
    if intent == "press":
        if not keys:
            return {"ok": False, "error": "press needs keys, e.g. 'ctrl+s'."}
        return {"ok": True, "rung": "input", "intent": intent, "keys": keys, "target": target}

    # 2. a UI element
    el, score = (match(elements or [], target) if (match and target) else (None, 0.0))
    if el is not None and score >= MIN_SCORE:
        verb = UIA_VERB.get(intent)
        if verb and (verb != "set_value" or "Value" in (el.get("patterns") or [])):
            return {"ok": True, "rung": "element", "intent": intent, "verb": verb, "element": el,
                    "score": score, "text": text, "target": target}
        cx, cy = _center(el)  # double/right click, scroll or a field without a value: real input on it
        return {"ok": True, "rung": "input", "intent": intent, "at": [round(cx), round(cy)], "element": el,
                "score": score, "text": text, "target": target}

    # 3. a pixel of the last look
    if x is not None and y is not None and float(x) >= 0 and float(y) >= 0:
        if not look:
            return {"ok": False, "error": "Look first (handmouse_agent_look): x and y are pixels of that image."}
        s = float(look.get("scale") or 1)
        ox, oy = (look.get("origin") or [0, 0])[:2]
        px, py = ox + float(x) * s, oy + float(y) * s
        if not _inside(px, py, look):
            return {"ok": False, "error": "That point is outside the window the agent looked at."}
        return {"ok": True, "rung": "input", "intent": intent, "at": [round(px), round(py)], "text": text,
                "target": target}

    if intent in ("type", "scroll") and not target:
        return {"ok": True, "rung": "input", "intent": intent, "text": text, "target": ""}  # where the focus is
    hint = f" Closest: '{el['name']}' ({score})." if el is not None else ""
    return {"ok": False, "error": f"Couldn't find {target!r}.{hint} Call handmouse_agent_elements, "
                                  "or handmouse_agent_look and give x, y on that image."}


def describe(plan: dict) -> str:
    """One line for logs, recipes and the rehearse view."""
    r = plan.get("rung")
    if r == "tool":
        return f"tool {plan['tool']}"
    if r == "element":
        el = plan["element"]
        return f"{plan['verb']} {el.get('role')} '{el.get('name')}'" + (" with text" if plan.get("text") else "")
    what = plan.get("keys") or (f"'{plan['element']['name']}'" if plan.get("element") else "")
    at = f"at {plan['at'][0]},{plan['at'][1]}" if plan.get("at") else ""
    return " ".join(p for p in (plan["intent"], what, at) if p)


VERBS = {"click": "Clicking", "double_click": "Double-clicking", "right_click": "Right-clicking",
         "type": "Typing into", "press": "Pressing", "scroll": "Scrolling", "focus": "Going to", "do": "Running"}


def human(plan: dict) -> tuple[str, str]:
    """(line, target) for the on-screen bar and agent cursor: ('Clicking Build Verse', 'Build Verse')."""
    if plan.get("rung") == "tool":
        words = str(plan.get("tool", "")).replace("workspace_", "").replace("_", " ")
        return f"Running {words}".strip(), ""
    target = str((plan.get("element") or {}).get("name") or plan.get("target") or "")
    if plan.get("intent") == "press":
        target = str(plan.get("keys") or target)
    verb = VERBS.get(plan.get("intent"), "Doing")
    if plan.get("intent") == "type" and not target:
        verb = "Typing"
    return f"{verb} {target}".strip(), target


def where(plan: dict) -> tuple[list | None, list | None]:
    """(point, box) on screen for the agent cursor and the target outline, or (None, None)."""
    el = plan.get("element")
    box = [int(el.get("x", 0)), int(el.get("y", 0)), int(el.get("w", 0)), int(el.get("h", 0))] if el else None
    if plan.get("at"):
        return [int(plan["at"][0]), int(plan["at"][1])], box
    if box:
        return [box[0] + box[2] // 2, box[1] + box[3] // 2], box
    return None, None


OWN_CURSOR_MISS = "Nothing there takes the agent's own cursor. Turn off 'Own cursor' in the agent's Settings for this app."


def _own_cursor(plan: dict, intent: str, at, hwnd: int, iw, stop) -> dict:
    """Click, scroll and type with window messages: the person's mouse, keyboard focus and window stay put."""
    did = describe(plan)
    if intent == "type":
        target = iw.post_click(at[0], at[1], hwnd) if at else (hwnd and iw.focus_of(hwnd))
        if not target:
            return {"ok": False, "error": OWN_CURSOR_MISS if at else "No window to type into: say where."}
        text = plan.get("text", "")
        # the clicked control itself: its queue handles the click before the letters
        n = iw.post_text(target, text, stop, plan.get("pace", iw.TYPE_PAUSE_S))
        return {"ok": n == len(iw.plan_post_text(text)), "did": did, "typed": n, "own_cursor": True}
    if intent == "scroll":
        try:
            notches = int(float(plan.get("text") or 3))
        except ValueError:
            return {"ok": False, "error": "scroll text is the number of notches, e.g. '3' or '-3'."}
        if not at:
            return {"ok": False, "error": "Say where to scroll."}
        ok = iw.post_scroll(at[0], at[1], notches, hwnd)
    elif not at:
        return {"ok": False, "error": "No point to act on."}
    else:
        ok = bool(iw.post_click(at[0], at[1], hwnd, "right" if intent == "right_click" else "left",
                                2 if intent == "double_click" else 1))
    return {"ok": True, "did": did, "own_cursor": True} if ok else {"ok": False, "error": OWN_CURSOR_MISS}


class _NoGuard:
    def moving(self):
        pass

    def expect(self, x, y):
        pass


def execute(plan: dict, *, hwnd: int, call_tool, uia, iw, parse_keys, stop, dpi, guard=None) -> dict:
    """Carry out a plan the mode allows. Returns {ok, did, ...}. guard watches for the panic key and takeover."""
    guard = guard or _NoGuard()

    def move_send(recs, at):
        guard.moving()
        sent = iw.send(recs)
        guard.expect(at[0], at[1])
        return sent

    rung = plan["rung"]
    if rung == "tool":
        try:
            return {"ok": True, "did": describe(plan), "result": call_tool(plan["tool"], plan.get("arguments") or {})}
        except ValueError as exc:
            return {"ok": False, "error": f"{plan['tool']} failed: {exc}"}
    if rung == "element":
        out = uia.act_on(hwnd, plan["element"], plan["verb"], plan.get("text", ""))
        return {**out, "did": describe(plan)} if out.get("ok") else out
    # real input
    intent = plan["intent"]
    with dpi():
        vs = iw.virtual_screen()
        if intent == "press":
            try:
                recs = iw.plan_chord(parse_keys(plan["keys"]))
            except ValueError as exc:
                return {"ok": False, "error": f"Keys: {exc}"}
            sent = iw.send(recs)
            return {"ok": sent == len(recs), "did": describe(plan)}
        at = plan.get("at")
        if plan.get("own_cursor"):
            return _own_cursor(plan, intent, at, hwnd, iw, stop)
        if intent == "type":
            if at:
                move_send(iw.plan_click(at[0], at[1], vs), at)
            n = iw.type_text(plan.get("text", ""), stop, plan.get("pace", iw.TYPE_PAUSE_S))
            return {"ok": n == len(iw.plan_text(plan.get("text", ""))), "did": describe(plan), "typed": n}
        if intent == "scroll":
            try:
                notches = int(float(plan.get("text") or 3))
            except ValueError:
                return {"ok": False, "error": "scroll text is the number of notches, e.g. '3' or '-3'."}
            at = at or [vs[0] + vs[2] // 2, vs[1] + vs[3] // 2]
            recs = iw.plan_scroll(at[0], at[1], notches, vs)
        elif not at:
            return {"ok": False, "error": "No point to act on."}
        else:
            button = "right" if intent == "right_click" else "left"
            recs = iw.plan_click(at[0], at[1], vs, button, 2 if intent == "double_click" else 1)
        sent = move_send(recs, at)
        return {"ok": sent == len(recs), "did": describe(plan)}
