"""Hand Mouse agent: the eyes, hands and ears the Ducky chat agent uses to act on this PC.

There is no planner here. The chat agent plans; these tools see the screen, resolve a
described target to a real action (a Ducky tool, a UI Automation element, or a pixel as
the last resort) and act within the mode the person picked.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from pathlib import Path

from . import act, eyes, guard_win, hud, hud_src, input_win, live, modes, recipes, safety, speech, uefn_lane, uia, voice

AGENT_INTENT = r"\b(hand ?mouse|screen agent|voice control|point and say|click that|what is this)\b"
ELEMENTS_FRESH_S = 60
RUN_GAP_S = 300  # steps further apart than this start a new run (for recipes)
STOP = threading.Event()  # set by stop / panic: typing ends at the next character
_LISTEN: dict = {"listener": None}  # push to talk, only while turned on
# the on-screen bar, the voice and the chat being followed; stopped_at: refuse new actions for a moment
_RUN: dict = {"overlay": None, "speaker": None, "follow": None, "chat": "", "stopped_at": 0.0}
CHAT_KEY = "agent.local.chat"
STOP_HOLD_S = 20  # after a Stop, actions wait this long unless the person talks again
LIVE_WORDS_MAX_S = 2.5  # a live-words transcription slower than this turns them off (they'd lag the PC)


def unload() -> None:
    STOP.set()
    _RUN["follow"] = None
    if _LISTEN["listener"] is not None:
        _LISTEN["listener"].stop()
    if _RUN["speaker"] is not None:
        _RUN["speaker"].hush()
    if _RUN["overlay"] is not None:
        _RUN["overlay"].stop()
    if _RUN.get("stt") is not None:
        _RUN["stt"].stop()
    if sys.platform == "win32":
        input_win.release_all()


def stop_orphans() -> int:
    """Listeners, bars, speech servers and voices left by an earlier copy of this plugin: an update loads
    a new copy while the old copy's threads keep running (two agents hearing the same mic, one that no
    Stop reaches). Stops them all, so only one agent ever listens. Returns how many were running."""
    import gc

    found = 0
    for obj in gc.get_objects():
        cls = type(obj)
        mod, name = str(getattr(cls, "__module__", "")), cls.__name__
        try:
            if name == "Listener" and mod.endswith("agent.voice") and obj.alive():
                obj.stop()
                found += 1
            elif name == "Server" and mod.endswith("agent.speech") and obj.running():
                obj.stop()
                found += 1
            elif name == "Overlay" and mod.endswith("agent.hud") and obj.running():
                obj.stop()
                found += 1
            elif name == "Speaker" and mod.endswith("agent.live"):
                obj.hush()
        except Exception:  # one odd leftover never stops the plugin loading
            continue
    return found


def _parse_keys():
    """Hand Mouse's own key parser ('ctrl+shift+t' -> virtual keys), shared with its gestures."""
    from .. import parse_keys
    return parse_keys


def _setting(plugin_id: str, key: str, default):
    try:
        from frontend.ui_web.plugin_host_api import prefs_plugin_get
        value = (prefs_plugin_get(plugin_id) or {}).get(key)
    except Exception:  # settings unreadable: the safe default
        return default
    return default if value in (None, "") else value


def _allow_drive(plugin_id: str) -> bool:
    return bool(_setting(plugin_id, "allow_drive", False))


def register_agent(api) -> None:
    data = api.data
    left = stop_orphans()  # nothing of this copy exists yet: everything running belongs to an older one
    if left:
        api.log(f"agent: stopped {left} leftover listener/bar/speech from an earlier copy")

    def adir() -> Path:
        # this PC only: screenshots never sync, whatever the plugin's data choice
        p = Path(api.local_dir()) / "agent"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def write_local(name: str, value) -> None:
        tmp = adir() / (name + ".tmp")
        tmp.write_text(json.dumps(value), encoding="utf-8")
        os.replace(tmp, adir() / name)

    # ---------- what the agent is doing: the on-screen bar, the voice ----------

    board = hud.Board(adir())
    busy_flag = Path(api.local_dir()) / "agent_busy"  # the hand tracker steps aside while it exists

    def setting(key: str, default):
        return _setting(api.plugin_id, key, default)

    def ensure_bar() -> None:
        if sys.platform != "win32" or not setting("show_bar", True):
            return
        if _RUN["overlay"] is None:
            panic = guard_win.PANIC_VK.get(str(setting("panic_key", "F12")).upper(), 0x7B)
            _RUN["overlay"] = hud.Overlay(board, on_stop=lambda why: stop_agent(why, cancel_chat=True), panic_vk=panic,
                                          on_mic=lambda on: listen(on, _LISTEN.get("chat", "")),
                                          on_close=lambda: turn_off("the bar's close button"))
        out = _RUN["overlay"].start(Path(api.local_dir()) / "venv" / "Scripts" / "pythonw.exe", hud_src.HUD)
        if not out.get("ok"):
            api.log(f"on-screen bar: {out.get('error')}")

    def bar_up() -> bool:
        return _RUN["overlay"] is not None and _RUN["overlay"].running()

    def speaker() -> live.Speaker:
        if _RUN["speaker"] is None:
            from backend import plugin_api  # Ducky's own Windows voice (the chat's read-aloud)

            def on_speaking(on: bool, line: str) -> None:
                if on:
                    board.set("speaking", line=line)
                elif board.snapshot()["state"] == "speaking":
                    board.set("thinking" if _RUN["follow"] else board.base)

            _RUN["speaker"] = live.Speaker(lambda text, v: live.synth(plugin_api._run, text, v), on_speaking,
                                           str(setting("voice", "") or ""))
        return _RUN["speaker"]

    def voices() -> dict:
        """Every voice this Ducky speaks with: Windows' own, then each TTS plugin's (as live chat lists them)."""
        from backend import plugin_api
        rows, errors = [{"id": "", "label": "Windows default"}], []
        if sys.platform == "win32":
            win = plugin_api._run("", "") or {}
            rows += [{"id": v["id"], "label": f"{v.get('label') or v['id']} ({v.get('lang') or 'Windows'})"}
                     for v in win.get("voices") or [] if isinstance(v, dict) and v.get("id")]
            if not win.get("ok"):
                errors.append(str(win.get("error") or "Windows voices failed."))
        try:
            rows += live.plugin_voices()
        except Exception as exc:  # an older Ducky: Windows voices only
            errors.append(f"Plugin voices: {str(exc)[:120]}")
        return {"ok": True, "voices": rows, "current": str(setting("voice", "") or ""), "errors": errors}

    def say_now(text: str = "", voice_id: str | None = None) -> dict:
        """Speak one line now and wait: {ok, played_s} or why it couldn't (the voice test)."""
        from backend import plugin_api
        line = " ".join(str(text or "This is how I sound.").split())[:300]
        v = str(setting("voice", "") or "") if voice_id is None else str(voice_id)
        t0 = time.monotonic()
        out = live.synth(plugin_api._run, line, v) or {}
        if not out.get("ok") or not out.get("audio_base64"):
            return {"ok": False, "voice": v, "error": str(out.get("error") or "The voice gave no audio.")}
        made = round(time.monotonic() - t0, 2)
        sp = speaker()
        sp.hush()
        sp.cut.clear()
        t1 = time.monotonic()
        try:
            sp._play(base64.b64decode(out["audio_base64"]), str(out.get("mime") or "audio/wav"))
        except Exception as exc:
            return {"ok": False, "voice": v, "error": f"Couldn't play it: {exc}"}
        return {"ok": True, "voice": v, "made_s": made, "played_s": round(time.monotonic() - t1, 2)}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_say(text: str = "", voice: str = "") -> dict:
        """Say one line out loud now with the agent's voice (voice = an id from handmouse_agent_voices to try another) and wait until it's spoken. Returns how long making and playing took, or why it couldn't speak."""
        return say_now(text, voice or None)

    api.register_panel_rpc("agent_say", lambda text="", voice="": say_now(text, voice or None))

    def mics() -> dict:
        names = voice.mic_names() if sys.platform == "win32" else []
        return {"ok": True, "mics": [""] + names, "current": str(setting("mic", "") or ""),
                "note": "'' = Windows' default recording device."}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_mics() -> dict:
        """The microphones the Hand Mouse agent can listen with ('' = Windows' default) and the one it uses. Pick one with handmouse_agent_settings({'mic': <its name>})."""
        return mics()

    api.register_panel_rpc("agent_mics", lambda: mics())

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_voices() -> dict:
        """Every voice the Hand Mouse agent can talk with (Windows' own and each TTS plugin's) and the current one. Set one with handmouse_agent_settings({'voice': <its id>})."""
        return voices()

    api.register_panel_rpc("agent_voices", lambda: voices())

    def talk_back() -> bool:
        return bool(setting("talk_back", True))

    def look(target: str = "", max_width: int = eyes.MAX_W) -> dict:
        try:
            max_w = max(320, min(1920, int(max_width or eyes.MAX_W)))
        except (TypeError, ValueError):
            max_w = eyes.MAX_W
        shot = eyes.capture(target, max_w)
        if not shot.get("ok"):
            return shot
        path = adir() / "look.png"
        path.write_bytes(shot.pop("png"))
        meta = {**shot, "path": str(path), "t": time.time()}
        write_local("last_look.json", meta)  # handmouse_agent_act maps image pixels back to the screen with it
        return {**meta, "chat_view": {"title": f"Looked at: {shot['title'][:60]}", "media": [str(path)]},
                "note": "Image pixels × scale + origin = screen pixels."}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_look(target: str = "", max_width: int = 1280) -> dict:
        """Screenshot for the Hand Mouse agent: target '' = the window in front, part of a window title ('UEFN', 'Notepad'), or 'screen' for the primary monitor. Returns a PNG path, its size, scale and origin (image px × scale + origin = screen px) and a hash that stays equal while nothing changes."""
        return look(target, max_width)

    def look_for_panel(target: str = "", max_width: int = 960) -> dict:
        out = look(target, max_width)
        if out.get("ok"):
            out["url"] = getattr(api, "media_url", lambda _p: "")(out["path"])
            out.pop("chat_view", None)
        return out

    api.register_panel_rpc("agent_look", lambda target="", max_width=960: look_for_panel(target, max_width))

    def elements(target: str = "", max_count: int = 300) -> dict:
        if sys.platform != "win32":
            return {"ok": False, "error": "Hand Mouse's agent reads UI elements on Windows only."}
        found = eyes.find_window(target)
        if not found:
            return {"ok": False, "error": f"No visible window matches {target!r}."}
        hwnd, title = found
        try:
            cap = max(20, min(800, int(max_count or 300)))
        except (TypeError, ValueError):
            cap = 300
        out = uia.list_elements(hwnd, cap)
        if out.get("ok"):
            write_local("last_elements.json", {"hwnd": hwnd, "title": title, "t": time.time(),
                                               "elements": out["elements"]})
            # compact rows for the model: #id role 'name' (x,y,w,h)
            out["lines"] = [f"#{e['id']} {e['role']} '{e['name']}' ({e['x']},{e['y']},{e['w']},{e['h']})"
                            + ("" if e.get("enabled", True) else " disabled") + (" password" if e.get("password") else "")
                            for e in out["elements"]]
            out.pop("elements")
        return {**out, "title": title, "hwnd": hwnd}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_elements(target: str = "", max_count: int = 300) -> dict:
        """UI elements (buttons, fields, tabs, menu items) of a window for the Hand Mouse agent, one line each: '#id role name (x,y,w,h)' in screen pixels. target '' = the window in front, or part of its title. Password fields are listed but never read."""
        return elements(target, max_count)

    api.register_panel_rpc("agent_elements", lambda target="", max_count=300: elements(target, max_count))

    def read_local(name: str, default=None):
        try:
            return json.loads((adir() / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    # ---------- mode ----------

    def set_mode(mode: str = "") -> dict:
        cur = modes.current_mode(data)
        mode = str(mode or "").strip().lower()
        if not mode:
            return {"ok": True, "mode": cur, "allow_drive": _allow_drive(api.plugin_id)}
        why = modes.check_switch(mode, _allow_drive(api.plugin_id))
        if why:
            return {"ok": False, "error": why, "mode": cur}
        try:
            data.put(modes.MODE_KEY, {"name": "Agent mode", "mode": mode})
        except PermissionError as exc:
            return {"ok": False, "error": str(exc), "mode": cur}
        STOP.clear()
        api.changeset.record(command="handmouse_agent_mode", kind="agent", ident="mode", facet="value",
                             before={"mode": cur}, slot=f"{api.plugin_id}://agent/mode/value",
                             inverse=[{"command": "handmouse_agent_mode", "params": {"mode": cur}}])
        return {"ok": True, "mode": mode, "was": cur}

    # ---------- the agent's settings (its own Settings card, not the app's Settings) ----------

    def listening() -> bool:
        cur = _LISTEN["listener"]
        return cur is not None and cur.alive()

    def agent_settings(patch=None) -> dict:
        try:
            from frontend.ui_web.plugin_host_api import prefs_plugin_get, prefs_plugin_set
        except ImportError as exc:
            return {"ok": False, "error": f"Settings can't be read here: {exc}"}
        changes, why = modes.clean_prefs(patch)
        if why:
            return {"ok": False, "error": why}
        prefs = prefs_plugin_get(api.plugin_id)
        if changes:
            prefs.update(changes)
            prefs_plugin_set(api.plugin_id, prefs)  # the whole slot: every other key kept
            if changes.get("allow_drive") is False and modes.current_mode(data) == "drive":
                data.put(modes.MODE_KEY, {"name": "Agent mode", "mode": "assist"})  # Drive turned off under it
            if _RUN["overlay"] is not None and ({"panic_key", "show_bar"} & changes.keys()):
                _RUN["overlay"].stop()
                _RUN["overlay"] = None  # rebuilt with the new panic key on the next bar
                if listening():
                    ensure_bar()
            if "voice" in changes:
                speaker().voice = changes["voice"]  # the panel plays a sample through agent_say
            if listening() and ({"talk_key", "talk_mode", "mic"} & changes.keys()):
                chat = _LISTEN.get("chat", "")
                listen(False)
                listen(True, chat)  # the new key or way of talking, now
        return {"ok": True, "settings": {k: prefs.get(k, d) if prefs.get(k) not in (None, "") else d
                                         for k, d in modes.PREFS.items()},
                "mode": modes.current_mode(data)}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_settings(changes: dict | None = None) -> dict:
        """Read the Hand Mouse agent's settings, or change some: panic_key (F12, PAUSE, END), talk_key (ctrl+alt+space, ctrl+shift+space, f8), allow_drive (bool), action_speed (deliberate, balanced, fast), talk_mode (push, hands_free), talk_back (bool), show_bar (bool), voice (a Windows voice name, plugin:<plugin id>:<voice id> for a TTS plugin's voice, '' = default; the panel's agent_voices lists them), own_cursor (bool), mic (a name from handmouse_agent_mics, '' = Windows' default). Change allow_drive only when the person asks."""
        return agent_settings(changes)

    api.register_panel_rpc("agent_settings", lambda patch=None: agent_settings(patch))

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_mode(mode: str = "") -> dict:
        """Read or switch the Hand Mouse agent's mode. '' = just read it. rehearse: plans and shows, acts on nothing. assist: acts through Ducky tools and UI elements, never moves the pointer. drive: also the real mouse and keyboard (needs 'Allow Drive mode' in the agent's Settings). Switch only when the person asks."""
        return set_mode(mode)

    api.register_panel_rpc("agent_mode", lambda mode="": set_mode(mode))

    # ---------- act ----------

    def remember_step(plan: dict, did: str) -> None:
        run = read_local("last_run.json", {}) or {}
        now = time.time()
        if now - float(run.get("t", 0)) > RUN_GAP_S:
            run = {"started": now, "steps": []}
        step = {"rung": plan["rung"], "intent": plan.get("intent"), "did": did, "target": plan.get("target", "")}
        if plan["rung"] == "tool":
            step.update(tool=plan["tool"], arguments=plan.get("arguments") or {})
        elif plan.get("element"):
            step.update(role=plan["element"].get("role"), name=plan["element"].get("name"))
        elif plan.get("keys"):
            step["keys"] = plan["keys"]
        # ponytail: typed text is never kept (could be private); recipes re-ask the agent for it
        run["steps"] = (run.get("steps") or [])[-49:] + [step]
        run["t"] = now
        write_local("last_run.json", run)

    def do_act(intent: str = "", target: str = "", text: str = "", keys: str = "", x: float = -1, y: float = -1,
               window: str = "", confirmed: bool = False) -> dict:
        if not str(intent or "").strip() and not keys:
            return {"ok": False, "error": "Say what to do: intent click | double_click | right_click | type | press | scroll | focus | do."}
        held = STOP_HOLD_S - (time.time() - _RUN["stopped_at"])
        if held > 0:
            return {"ok": False, "stopped": True,
                    "error": "The person pressed Stop. Don't go on with this task: ask them what to do next.",
                    "retry_after_s": round(held)}
        mode = modes.current_mode(data)
        look = read_local("last_look.json")
        els, hwnd = [], 0
        if sys.platform == "win32":
            found = eyes.find_window(window or (look or {}).get("title", ""))
            hwnd = found[0] if found else 0
            cached = read_local("last_elements.json") or {}
            if cached.get("hwnd") == hwnd and time.time() - float(cached.get("t", 0)) < ELEMENTS_FRESH_S:
                els = cached.get("elements") or []
            elif hwnd and target:
                fresh = uia.list_elements(hwnd)
                els = fresh.get("elements") or []
                if fresh.get("ok"):
                    write_local("last_elements.json", {"hwnd": hwnd, "title": found[1], "t": time.time(), "elements": els})
        plan = act.plan_action(intent, target, text, keys, x, y, elements=els, look=look,
                               route=uefn_lane.route, match=uia.match)
        if not plan.get("ok"):
            return plan
        line = act.describe(plan)
        say, label = act.human(plan)
        point, box = act.where(plan)
        shown = dict(target=label, point=point, box=box)
        ensure_bar()
        reason = safety.needs_confirmation(intent, target, text, keys, tool=plan.get("tool", ""))
        if mode == "rehearse" or not modes.allows(mode, plan["rung"]):
            board.set("done", line=f"Would be {say[0].lower() + say[1:]}" if say else "", **shown)
            return {"ok": True, "done": False, "mode": mode, "would": line, "rung": plan["rung"],
                    "at": plan.get("at"), "would_ask_first": reason, "note": modes.why_not(mode, plan["rung"])}
        if reason and not confirmed:
            board.set("needs_ok", line=f"{say}: it {reason}", **shown)
            return {"ok": False, "needs_confirmation": True, "would": line, "reason": reason,
                    "note": f"This {reason}. Ask the person; call again with confirmed=true only if they say yes."}
        if sys.platform != "win32" and plan["rung"] != "tool":
            return {"ok": False, "error": "Hand Mouse's agent acts on Windows only."}
        STOP.clear()
        sp = hud.speed(str(setting("action_speed", "balanced")))
        board.speed = str(setting("action_speed", "balanced"))
        plan["pace"] = sp["type_s"]
        # own cursor: messages to the window, the person keeps their mouse (keys still need the real keyboard)
        plan["own_cursor"] = plan["rung"] == "input" and intent != "press" and bool(setting("own_cursor", True))
        board.set("acting", line=say, phase="type" if intent == "type" else "click", **shown)
        if point and bar_up():
            time.sleep(min(1.0, sp["glide_s"]))  # the agent cursor gets there first, so you see where it acts
        run = dict(hwnd=hwnd, call_tool=api.call_tool, uia=uia, iw=input_win, parse_keys=_parse_keys(),
                   stop=STOP, dpi=eyes._DpiAware)

        def on_pause(on: bool) -> None:
            board.set("paused" if on else "acting", line=say, phase="click", **shown)

        try:
            busy_flag.write_text("1", encoding="utf-8")
            if plan["rung"] == "input" and not plan["own_cursor"]:
                with guard_win.Guard(STOP, setting("panic_key", "F12"), on_pause) as g:
                    out = act.execute(plan, guard=g, **run)
                if g.reason:
                    released = input_win.release_all()
                    board.set("stopped", line=f"Stopped: {g.reason}")
                    return {"ok": False, "stopped": g.reason, "released": released, "mode": mode,
                            "note": f"Stopped: {g.reason}. Ask the person before trying again."}
            else:
                out = act.execute(plan, **run)
        finally:
            busy_flag.unlink(missing_ok=True)
        if out.get("ok"):
            remember_step(plan, line)
            board.set("thinking", line=f"Done: {say}")  # the chat agent goes on from here
        else:
            board.set("thinking", line=f"Didn't work: {say}")
        return {**out, "mode": mode, "rung": plan["rung"]}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_act(intent: str = "", target: str = "", text: str = "", keys: str = "", x: float = -1,
                            y: float = -1, window: str = "", confirmed: bool = False) -> dict:
        """Do one thing on this PC through the Hand Mouse agent. intent: click | double_click | right_click | type (text) | press (keys like 'ctrl+s') | scroll (text = notches, + down) | focus | do (a named job like 'build verse'). target: what to act on in words ('the Build Verse button', 'search field'); or x, y on the last handmouse_agent_look image. It tries a Ducky tool first, then a UI element, then real input (Drive only). In rehearse mode it only says what it would do. If it returns needs_confirmation, ask the person and call again with confirmed=true only on their yes."""
        return do_act(intent, target, text, keys, x, y, window, confirmed)

    api.register_panel_rpc("agent_act", lambda intent="", target="", text="", keys="", x=-1, y=-1, window="",
                           confirmed=False: do_act(intent, target, text, keys, x, y, window, confirmed))

    def stop_agent(why: str = "Stop", cancel_chat: bool = False) -> dict:
        """cancel_chat: the person stopped it (bar, Esc twice, panic key, 'stop'): the chat's run ends too."""
        STOP.set()
        _RUN["gen"] = _RUN.get("gen", 0) + 1  # a turn still being heard is dropped, never sent after a Stop
        _RUN["stopped_at"] = time.time()
        released = input_win.release_all() if sys.platform == "win32" else []
        if _RUN["speaker"] is not None:
            _RUN["speaker"].hush()
        busy_flag.unlink(missing_ok=True)
        chat = _RUN["chat"] if _RUN["follow"] else ""
        _RUN["follow"] = None
        if cancel_chat and chat:
            try:
                api.call_tool("ducky_agent_stop", {"conv_id": chat})
            except Exception as exc:  # the chat may have finished already
                api.log(f"stop chat: {str(exc)[:160]}")
        board.set("stopped", line=f"Stopped ({why})")
        return {"ok": True, "stopped": True, "released": released, "why": why}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_stop() -> dict:
        """Stop the Hand Mouse agent now: typing ends at the next character and every key or button it holds is let go."""
        return stop_agent()

    api.register_panel_rpc("agent_stop", lambda: stop_agent("Stop in the panel", cancel_chat=True))

    # ---------- show on screen (guide) ----------

    def show(kind: str = "point", target: str = "", text: str = "", x: float = -1, y: float = -1,
             window: str = "", seconds: float = 20) -> dict:
        kind = str(kind or "point").lower()
        if kind == "clear":
            board.clear_marks()
            return {"ok": True, "cleared": True}
        if kind not in ("point", "box", "note"):
            return {"ok": False, "error": "kind is point, box, note or clear."}
        if sys.platform != "win32":
            return {"ok": False, "error": "Hand Mouse's agent shows things on Windows only."}
        look = read_local("last_look.json")
        els = []
        if target:
            found = eyes.find_window(window or (look or {}).get("title", ""))
            if found:
                els = uia.list_elements(found[0]).get("elements") or []
        plan = act.plan_action("focus", target, "", "", x, y, elements=els, look=look, match=uia.match)
        if not plan.get("ok"):
            return plan
        point, box = act.where(plan)
        if point is None:
            return {"ok": False, "error": "Name a control (target) or give x, y on the last look image."}
        rect = box if (kind == "box" and box) else [point[0], point[1], 0, 0]
        ensure_bar()
        m = board.mark(kind if rect[2] else ("note" if kind == "note" else "point"), rect, text, seconds)
        return {"ok": True, "shown": m, "on_screen": bar_up(),
                "note": "" if bar_up() else "The on-screen bar is off or Hand Mouse isn't set up, so nothing is drawn."}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_show(kind: str = "point", target: str = "", text: str = "", x: float = -1, y: float = -1,
                             window: str = "", seconds: float = 20) -> dict:
        """Guide the person on their screen without acting: kind point (a pulsing pointer), box (outline a control) or note (a label), at a control named in words (target) or x, y on the last handmouse_agent_look image; text = what to say there. kind clear removes them. Use it for 'show me where' questions."""
        return show(kind, target, text, x, y, window, seconds)

    api.register_panel_rpc("agent_show", lambda kind="point", target="", text="", x=-1, y=-1, window="", seconds=20:
                           show(kind, target, text, x, y, window, seconds))

    # ---------- point and say ----------

    def pointed() -> dict:
        if sys.platform != "win32":
            return {"ok": False, "error": "Hand Mouse's agent is on Windows only."}
        p = voice.cursor_and_window()
        p["element"] = uia.element_at(p["x"], p["y"])
        return {"ok": True, **p, "line": voice.describe_pointed(p)}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_pointed() -> dict:
        """What the person is pointing at right now with the cursor or their hand (Hand Mouse): screen point, window title and the UI element under it. Use it for 'click that' / 'what is this'."""
        return pointed()

    api.register_panel_rpc("agent_pointed", lambda: pointed())

    # ---------- push to talk ----------

    def chat_rows(cid: str) -> list[dict]:
        out = api.call_tool("ducky_read_chat", {"conv_id": cid})
        if isinstance(out, str):
            out = json.loads(out)
        return [r for r in (out or {}).get("messages") or [] if isinstance(r, dict)]

    def rows_when_saved(cid: str, wait_s: float) -> list[dict] | None:
        """The chat's rows, waiting up to wait_s for it to reach disk (Ducky saves chats a moment later).
        None = it isn't there."""
        deadline = time.monotonic() + wait_s
        while True:
            try:
                return chat_rows(cid)
            except Exception as exc:
                if "not found" not in str(exc).lower():
                    raise
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.3)

    def open_voice_chat() -> tuple[str, list[dict]]:
        """The voice chat and its rows: the given or saved one, else one new chat (made once, kept)."""
        given = str(_LISTEN.get("chat") or "")
        doc = data.get(CHAT_KEY) or {}
        saved = str(doc.get("chat_id") or "") if isinstance(doc, dict) else ""
        for cid in dict.fromkeys(c for c in (given, saved) if c):
            rows = rows_when_saved(cid, 1.5)
            if rows is not None:
                return cid, rows
        _LISTEN["chat"] = ""  # gone (deleted, or another project's): make one new voice chat
        made = api.call_tool("ducky_create_chat", {"title": "Hand Mouse voice"}) or {}
        cid = str(made.get("id") or made.get("chat_id") or made.get("conv_id") or "")
        if not cid:
            raise RuntimeError("Couldn't open a chat for voice.")
        data.put(CHAT_KEY, {"name": "Hand Mouse voice chat", "chat_id": cid})  # kept: never a new chat each turn
        rows = rows_when_saved(cid, 6.0)
        return cid, rows or []  # still saving: it starts empty anyway

    def follow(cid: str, rows: list[dict]) -> None:
        """Speak and show what the chat's agent writes and does until it goes quiet."""
        f = live.Follower()
        f.start(rows)
        token = object()
        _RUN.update(follow=token, chat=cid)

        def loop() -> None:
            misses = 0
            while _RUN["follow"] is token:
                time.sleep(live.FOLLOW_POLL_S)
                try:
                    new = f.step(chat_rows(cid))
                    misses = 0
                except Exception as exc:  # the chat is busy saving: try again next poll, but never forever
                    misses += 1
                    api.log(f"follow chat: {str(exc)[:160]}")
                    if misses >= 20:
                        break
                    continue
                for kind, text in new:
                    if kind == "ask":  # a question card the person can't see: say it, they answer out loud
                        board.say("ducky", text)
                        speaker().say(text)
                    elif kind == "say":
                        board.say("ducky", text)
                        if talk_back():
                            speaker().say(text)
                    elif board.snapshot()["state"] in ("thinking", "sending", "ready", "off"):
                        board.set("thinking", line=text.rstrip("."))
                if f.idle():
                    break
            if _RUN["follow"] is token:
                _RUN["follow"] = None
                if board.snapshot()["state"] in ("thinking", "sending"):
                    board.set(board.base)

        threading.Thread(target=loop, daemon=True, name="handmouse-agent-follow").start()

    def lane(words: str, rows: list[dict]) -> dict:
        """Ducky's own live voice lane: a quick spoken answer, or one line and the turn goes to the agent."""
        try:
            from backend.plugin_api import run_voice_lane
            return run_voice_lane(words, recent=live.recent_pairs(rows), agent_running=bool(_RUN["follow"]),
                                  work_status=str(board.snapshot().get("line") or ""),
                                  model=str(setting("voice_model", "") or ""))
        except Exception as exc:  # no voice model set up: the agent takes every turn
            return {"ok": False, "action": "agent", "text": "", "error": str(exc)[:200]}

    def panel_call(name: str, args: dict, timeout):
        from backend.uefn_plugins.plugin_host import rust  # Ducky-Backend's panel methods

        return rust.call(name, args, timeout=timeout)

    def speech_root() -> Path:
        return Path(api.local_dir()) / "speech"

    def fast_speech() -> speech.Server | None:
        """Hand Mouse's own fast offline speech; None while it sets itself up (once, in the background)."""
        if speech.ready(speech_root()):
            if _RUN.get("stt") is None:
                _RUN["stt"] = speech.Server(speech_root())
            return _RUN["stt"]
        if not str(_RUN.get("stt_setup") or "").startswith(("running", "failed")):
            _RUN["stt_setup"] = "running"
            threading.Thread(target=setup_speech, daemon=True, name="handmouse-agent-speech-setup").start()
        return None

    def setup_speech() -> None:
        shown = [-1]

        def progress(share: float) -> None:
            pct = int(share * 100) // 10 * 10  # the bar line moves in 10 % steps, never a flicker
            if pct != shown[0]:
                shown[0] = pct
                set_ready_line(f"Setting up fast speech ({speech.SETUP_MB} MB, once): {pct}%")

        try:
            speech.install(speech_root(), progress)
            _RUN["stt_setup"] = "done"
            set_ready_line("")
            if listening():
                warm_fast_speech()  # the first turn doesn't wait for the model
        except Exception as exc:
            _RUN["stt_setup"] = f"failed: {str(exc)[:160]}"
            set_ready_line("")
            api.log(f"fast speech setup: {str(exc)[:200]}")

    def warm_fast_speech() -> None:
        """Start the speech server and run its slow first pass now (a minute on a busy PC), not on your first turn."""
        srv = fast_speech()
        if srv is None or srv.warm or _RUN.get("warming"):
            return
        _RUN["warming"] = True
        try:
            set_ready_line("Getting speech ready (first time this session)…")
            srv.warm_up()
        except Exception as exc:  # the first turn tries again, or falls back
            api.log(f"fast speech: {str(exc)[:160]}")
        finally:
            _RUN["warming"] = False
            set_ready_line("")

    def transcribe(pcm: bytes, live_words: bool = False) -> dict:
        """Words for a recording: Hand Mouse's fast speech; Ducky's own engine only if that can't run."""
        wav = voice.wav_bytes(voice.boost(pcm))
        srv = fast_speech()
        if srv is not None:
            if live_words and not srv.warm:
                return {"ok": False, "error": "not warm"}  # a cold pass would hold up the real turn
            gen = _RUN.get("gen", 0)
            try:
                return {"ok": True, "text": srv.transcribe(wav), "engine": "fast"}
            except Exception as exc:
                if live_words:
                    return {"ok": False, "error": str(exc)}
                fast_error = f"Fast speech: {exc}"
                if _RUN.get("gen", 0) != gen or not listening():
                    return {"ok": False, "error": "stopped"}  # turned off meanwhile: never start it again
                try:  # one fresh server, then give up: never a loop
                    return {"ok": True, "text": srv.transcribe(wav), "engine": "fast"}
                except Exception:
                    return {"ok": False, "error": fast_error}
        if live_words:
            return {"ok": False, "error": "not ready"}
        if str(_RUN.get("stt_setup") or "") == "running":
            return {"ok": False, "error": "Speech is still setting up: say it again when the bar says Just talk."}
        from backend.voice.transcription import transcribe_audio  # fast speech failed to set up: Ducky's own
        audio = base64.b64encode(wav).decode("ascii")
        return voice.hear(audio, transcribe_audio, panel_call, note=lambda line: board.set("sending", line=line))

    def set_ready_line(line: str) -> None:
        """The line the bar shows while it waits for you ('' = the usual one); kept across turns."""
        _RUN["ready_line"] = line
        board.ready_line = ready_line()
        if board.snapshot()["state"] == "ready":
            board.set("ready")

    def ready_line() -> str:
        if _RUN.get("ready_line"):
            return _RUN["ready_line"]
        if str(setting("talk_mode", "hands_free")) == "hands_free":
            return "Just talk"
        return f"Hold {setting('talk_key', 'ctrl+alt+space')} to talk"

    def on_partial(pcm: bytes) -> None:
        """Live words on the bar while the person talks (fast speech only; off for good if one is slow)."""
        if _RUN.get("live_off") or _RUN.get("final_busy") or voice.peak_level(pcm) < voice.SILENT:
            return
        t0 = time.monotonic()
        out = transcribe(pcm, live_words=True)
        _RUN["partial_s"] = round(time.monotonic() - t0, 2)
        if out.get("ok") and _RUN["partial_s"] > LIVE_WORDS_MAX_S:
            _RUN["live_off"] = True  # this PC is too busy for live words: they'd lag everything
            api.log(f"live words off: one took {_RUN['partial_s']} s")
        words = str(out.get("text") or "").strip()
        if out.get("ok") and not voice.is_noise(words) and board.snapshot()["state"] == "listening":
            board.set_partial(words)

    def hearing_clock(t0: float) -> None:
        """Seconds on the bar while speech to text works, so a slow PC shows progress, not a stuck line."""
        while _RUN.get("final_busy"):
            time.sleep(1.0)
            snap = board.snapshot()
            if _RUN.get("final_busy") and snap["state"] == "sending" and str(snap.get("line") or "").startswith("Hearing you"):
                board.set("sending", line=f"Hearing you · {int(time.monotonic() - t0)} s")

    def on_talk(pcm: bytes, p: dict) -> None:
        result = {"t": time.time()}
        try:
            if p.get("error"):
                raise RuntimeError(p["error"])
            if len(pcm) < voice.RATE * 2 // 4:  # under a quarter second: a tap, not speech
                raise RuntimeError("Too short: hold the talk key while you speak.")
            if voice.peak_level(pcm) < voice.SILENT:
                raise RuntimeError("Only silence: check your microphone (Windows sound settings, input device).")
            board.set("sending", line="Hearing you")
            t0, gen = time.monotonic(), _RUN.get("gen", 0)
            _RUN["final_busy"] = True
            threading.Thread(target=hearing_clock, args=(t0,), daemon=True, name="handmouse-agent-clock").start()
            try:
                heard = transcribe(pcm)
            finally:
                _RUN["final_busy"] = False
            if _RUN.get("gen", 0) != gen or not listening():
                result.update(ok=False, error="Stopped before it was sent.")
                return  # Stop or Turn off while it was being heard: nothing is sent or said
            if not heard.get("ok"):
                raise RuntimeError(heard.get("error") or "Speech to text failed.")
            result["stt_s"] = round(time.monotonic() - t0, 2)
            result["engine"] = heard.get("engine") or "ducky"
            words = str(heard.get("text") or "").strip()
            if voice.is_noise(words):
                if str(setting("talk_mode", "hands_free")) == "hands_free":
                    result.update(ok=False, error="Only noise: nothing sent.")
                    board.set("ready")  # an open mic hears noise all day: back to 'Just talk', no error line
                    return
                raise RuntimeError("Heard no words: speak a little longer or closer to the mic.")
            board.say("you", words)
            if live.is_stop(words):
                stop_agent("you said stop", cancel_chat=True)
                result.update(ok=True, stopped=True)
                return
            _RUN["stopped_at"] = 0.0  # talking again lifts an earlier Stop
            STOP.clear()
            cid, rows = open_voice_chat()
            reply = lane(words, rows) if talk_back() else {"ok": False}
            spoken = str(reply.get("text") or "").strip() if reply.get("ok") else ""
            if spoken:
                board.say("ducky", spoken)
                speaker().say(spoken)
            if reply.get("ok") and reply.get("action") == "answer" and spoken:
                result.update(ok=True, chat_id=cid, answered=True)  # the voice model answered: no agent run
                return
            board.set("thinking", line="Working on it")
            msg = {"conv_id": cid, "message": voice.compose_message(words, p), "wait_for_reply": False}
            for tries_left in (3, 2, 1, 0):  # a chat made a moment ago may still be saving
                try:
                    api.call_tool("ducky_send_chat_message", msg)
                    break
                except Exception as exc:
                    if not tries_left or "not found" not in str(exc).lower():
                        raise
                    time.sleep(1.0)
            follow(cid, rows)
            result.update(ok=True, chat_id=cid, pointed=voice.describe_pointed(p), seconds=round(len(pcm) / (voice.RATE * 2), 1))
        except Exception as exc:  # shown in the panel and status; never the words themselves
            result.update(ok=False, error=str(exc)[:300])
            board.set(board.base if board.base != "off" else "ready", line=f"Didn't catch that: {str(exc)[:80]}")
            api.log(f"push to talk: {str(exc)[:200]}")
        finally:
            write_local("last_talk.json", result)

    def turn_off(why: str = "Turned off") -> dict:
        """Everything stops: the agent's run, the mic, the speech server and the bar (until listening is on again)."""
        stop_agent(why, cancel_chat=True)
        listen(False)
        if not setting("bar_off", False):
            agent_settings({"bar_off": True})
        board.pinned = False
        board.set("off")
        if _RUN["overlay"] is not None:
            _RUN["overlay"].stop()
        return {"ok": True, "off": True, "note": "Hand Mouse's agent is off. Turn Listening on to bring it back."}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_off() -> dict:
        """Turn the Hand Mouse agent fully off: stops what it is doing, the mic, its speech and the on-screen bar."""
        return turn_off()

    api.register_panel_rpc("agent_off", lambda: turn_off("Turn off in the panel"))

    def listen(on: bool = False, chat_id: str = "") -> dict:
        cur = _LISTEN["listener"]
        if bool(setting("listen_on", False)) != bool(on):
            agent_settings({"listen_on": bool(on)})  # remembered: listening comes back on with Ducky
        if not on:
            if cur is not None:
                cur.stop()
                _LISTEN["listener"] = None
                getattr(api, "release", lambda: None)()
            board.mic = False
            board.set("off")
            if _RUN.get("stt") is not None:
                _RUN["stt"].stop()  # the speech server only runs while listening
            return {"ok": True, "listening": False}
        if sys.platform != "win32":
            return {"ok": False, "error": "Push to talk is on Windows only."}
        talk = str(_setting(api.plugin_id, "talk_key", "ctrl+alt+space"))
        try:
            vks = _parse_keys()(talk)
        except ValueError as exc:
            return {"ok": False, "error": f"Talk key {talk!r}: {exc}"}
        _LISTEN["chat"] = str(chat_id or "")
        if cur is None or not cur.alive():
            root = adir().parent  # the hand tracker's folder: it holds talk_hold while a 'talk' gesture lasts

            def on_state(state: str) -> None:
                # 'talking' turns the cursor ring and the Hand Mouse panel into a listening sign
                flag = root / "talking"
                if state == "listening":
                    flag.write_text("1", encoding="utf-8")
                    if _RUN["speaker"] is not None:
                        _RUN["speaker"].hush()  # the person talks over it: stop speaking
                    board.set("listening")
                else:
                    flag.unlink(missing_ok=True)
                    if state == "ready" and board.snapshot()["state"] == "listening":
                        board.set("ready")
                    elif state == "off":
                        board.mic = False
                        board.set("off")

            hands_free = str(setting("talk_mode", "push")) == "hands_free"
            _LISTEN["listener"] = voice.Listener(
                vks, on_talk, uia.element_at, held=(root / "talk_hold").exists, on_state=on_state,
                on_level=board.set_level, hands_free=hands_free, on_partial=on_partial,
                device=voice.mic_id(str(setting("mic", "") or "")), busy=lambda: bool(_RUN.get("final_busy")),
                on_silent=lambda: board.set("ready", line="Your mic gives only silence: pick your microphone in the agent's Settings"),
                muted=lambda: bool(_RUN["speaker"] is not None and _RUN["speaker"].busy)).start()
            board.mic = True
            board.ready_line = ready_line()
            board.set("ready")
            threading.Thread(target=warm_fast_speech, daemon=True, name="handmouse-agent-warm").start()
            if setting("bar_off", False):
                agent_settings({"bar_off": False})  # turning listening on brings the bar back
            board.pinned = True
            ensure_bar()
            getattr(api, "keep_alive", lambda _r: None)("push to talk")
        return {"ok": True, "listening": True, "talk_key": talk, "chat_id": _LISTEN["chat"] or "(Hand Mouse voice chat)",
                "note": "Hands-free: just talk; it stays on until turned off (here or the bar's Mic switch)."
                if str(setting("talk_mode", "hands_free")) == "hands_free" else
                f"Hold {talk}, speak, let go. It turns itself off after {voice.IDLE_S // 60} idle minutes."}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_listen(on: bool = False, chat_id: str = "") -> dict:
        """Turn Hand Mouse push to talk on or off. While on: hold the talk key (the agent's Settings) or a hand gesture whose action is 'Talk to agent', speak, let go; the words and what the cursor or hand points at go to a Ducky chat (chat_id, or a 'Hand Mouse voice' chat it makes once). Uses Ducky's speech to text (Settings → Voice: offline Whisper or OpenAI, no key needed for offline)."""
        return listen(bool(on), chat_id)

    api.register_panel_rpc("agent_listen", lambda on=False, chat_id="": listen(bool(on), chat_id))

    # ---------- recipes ----------

    def last_run() -> dict:
        run = read_local("last_run.json", {}) or {}
        return {"ok": True, "steps": run.get("steps") or [], "started": run.get("started"), "t": run.get("t")}

    def save_recipe(name: str = "") -> dict:
        name = str(name or "").strip()[:80]
        if not name:
            return {"ok": False, "error": "Name the recipe, e.g. 'Rebuild Verse'."}
        steps = last_run()["steps"]
        if not steps:
            return {"ok": False, "error": "No finished steps yet: act in Assist or Drive first."}
        graph = recipes.run_to_graph(steps)
        try:
            saved = api.call_tool("save_workflow", {"name": name, "graph": graph, "folder": "Hand Mouse",
                                                    "description": f"Hand Mouse recipe: {len(steps)} steps."})
        except ValueError as exc:
            return {"ok": False, "error": f"Couldn't save the workflow: {exc}"}
        return {"ok": True, "name": name, "steps": [n["label"] for n in graph["nodes"] if n.get("label")],
                "workflow": saved}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_save_recipe(name: str = "") -> dict:
        """Save the Hand Mouse agent's last run (its finished steps) as a Ducky workflow named `name` in the 'Hand Mouse' folder, to replay with no model call. Typed text is never saved: those steps get an empty text to fill in."""
        return save_recipe(name)

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_last_run() -> dict:
        """The Hand Mouse agent's last run: its finished steps (what was done, by tool, element or input), oldest first."""
        return last_run()

    api.register_panel_rpc("agent_last_run", lambda: last_run())
    api.register_panel_rpc("agent_save_recipe", lambda name="": save_recipe(name))

    @api.register_pipeline_node("handmouse.agent_step")
    def node_agent_step(ctx: dict) -> dict:
        cfg = ctx.get("config") or {}
        if not str(cfg.get("intent") or "").strip():
            return {"ok": False, "done": False, "error": "Set the step's intent (click, type, press...)."}
        out = do_act(str(cfg.get("intent") or ""), str(cfg.get("target") or ""), str(cfg.get("text") or ""),
                     str(cfg.get("keys") or ""), window=str(cfg.get("window") or ""))
        if out.get("needs_confirmation"):  # never unattended: stop the recipe here
            out = {**out, "ok": False, "error": f"Stopped: this step {out.get('reason')}; run it by hand."}
        return {**out, "done": bool(out.get("ok") and out.get("done", True)), "result": out}

    def status() -> dict:
        mode = modes.current_mode(data)
        lst = _LISTEN["listener"]
        return {"ok": True, "mode": mode, "modes": list(modes.MODES),
                "can_act": sys.platform == "win32", "platform": sys.platform,
                "allow_drive": _allow_drive(api.plugin_id),
                "listening": bool(lst is not None and lst.alive()),
                # ready = waiting for the talk key or gesture, listening = recording now, sending = to speech to text
                "talk_state": lst.state if lst is not None and lst.alive() else "off",
                "talk_since": lst.since if lst is not None else 0,
                "talk_mode": str(setting("talk_mode", "push")),
                "bar": bar_up(),
                # what the on-screen bar shows: state, line, the conversation, pointers
                "live": board.snapshot(),
                "talk_key": str(_setting(api.plugin_id, "talk_key", "ctrl+alt+space")),
                # what the mic hears (0..1; a turn starts above threshold), turns sent and dropped as too short
                "mic": {"level": round(getattr(lst, "level_now", 0.0), 3), "peak": round(getattr(lst, "peak", 0.0), 3),
                        "threshold": round(getattr(lst, "threshold", 0.0), 3), "turns": getattr(lst, "turns", 0),
                        "dropped": getattr(lst, "dropped", 0)} if lst is not None else None,
                "live_words": {"on": not _RUN.get("live_off"), "last_s": _RUN.get("partial_s")},
                "speech": {"fast_ready": speech.ready(speech_root()), "setup": _RUN.get("stt_setup"),
                           "running": bool(_RUN.get("stt") is not None and _RUN["stt"].running()),
                           "warm": bool(_RUN.get("stt") is not None and _RUN["stt"].warm)},
                "voice_last": getattr(_RUN["speaker"], "last", None) if _RUN["speaker"] is not None else None,
                "last_talk": read_local("last_talk.json")}

    @api.tool(intent=AGENT_INTENT, listener=False)
    def handmouse_agent_status() -> dict:
        """Hand Mouse AI agent state: its mode (rehearse = plan only, assist = acts through apps without moving the pointer, drive = real mouse and keyboard) and whether it can act on this PC."""
        return status()

    @api.register_pipeline_node("handmouse.agent_status")
    def node_agent_status(ctx: dict) -> dict:
        return status()

    api.register_panel_rpc("agent_status", lambda: status())

    def boot() -> None:
        """With Ducky: the bar shows with its Mic switch OFF. The mic never turns itself on: only the person
        turns listening on (the panel or the bar), so it never hears anything by accident."""
        try:
            if setting("listen_on", False):
                agent_settings({"listen_on": False})
            if setting("bar_off", False):
                board.pinned = False  # turned off last time: stays off until listening is turned on
            else:
                ensure_bar()
        except Exception as exc:  # a mic or bar that can't start never stops the plugin loading
            api.log(f"agent boot: {str(exc)[:200]}")

    if sys.platform == "win32":
        t = threading.Timer(3.0, boot)
        t.daemon = True
        t.start()
