"""Source of the on-screen bar process (written to the agent folder and run by the Hand Mouse venv's pythonw).

It draws, from hud.json, 30 times a second:
- a bar at the top centre: state orb, mic level, what the agent does, Stop, and the conversation under it
- the agent's own cursor (violet) gliding to where it acts, with a ripple on a click, and an outline on the target
- pointers, outlines and notes the agent puts on screen
Every window except the bar lets clicks through; none of them takes the keyboard focus.
"""

HUD = r'''
import ctypes, ctypes.wintypes, json, math, os, sys, time

BG, EDGE, FG, MUTED, KEY = "#15151c", "#30303b", "#f4f4f5", "#a1a1aa", "#010203"
AGENT, YOU = "#8b5cf6", "#38bdf8"
COLORS = {"off": "#71717a", "ready": "#22c55e", "listening": "#f43f5e", "sending": "#fbbf24", "thinking": "#a78bfa",
          "speaking": "#34d399", "acting": "#60a5fa", "paused": "#fbbf24", "stopped": "#ef4444", "done": "#22c55e",
          "needs_ok": "#f59e0b"}
LABELS = {"off": "Not listening", "ready": "Ready", "listening": "Listening", "sending": "Got it",
          "thinking": "Thinking", "speaking": "Speaking", "acting": "Working", "paused": "Paused: you have the mouse",
          "stopped": "Stopped", "done": "Done", "needs_ok": "Needs your OK"}
STOPPABLE = ("listening", "sending", "thinking", "speaking", "acting", "paused", "needs_ok")
SHOW_POINTER = ("acting", "paused", "needs_ok")
ANIMATED = ("listening", "thinking", "speaking", "acting", "sending")


def ease(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def title(view):
    st = view.get("state", "off")
    line = str(view.get("line") or "")
    head = LABELS.get(st, st)
    if st == "listening":
        head += "… %.1f s" % max(0.0, view.get("now", 0) - view.get("t", 0))
    elif st in ("thinking", "sending") and not line:
        head += "…"
    return head, line


def visible(view, now):
    if view.get("pinned") or view.get("state", "off") != "off":  # pinned: the bar always shows
        return True
    tr = view.get("transcript") or []
    return bool(tr) and now - tr[-1]["t"] < 8


def wrap(text, n):
    out, cur = [], ""
    for w in str(text).split():
        if cur and len(cur) + len(w) + 1 > n:
            out.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        out.append(cur)
    return out


def bar_lines(view, n=64, keep=3):
    """The last turns for under the bar: [(who, text)], newest last. Your words so far while you talk
    come last, so you see them as they are heard."""
    turns = [("You" if r["who"] == "you" else "Ducky", r["text"]) for r in (view.get("transcript") or [])[-keep:]]
    live = view.get("partial") if view.get("state") in ("listening", "sending") else ""
    if live:
        turns.append(("You", live + " …"))
    rows = []
    for who, text in turns:
        for i, part in enumerate(wrap(text, n)[:4 if who == "Ducky" else 3]):
            rows.append((who if i == 0 else "", part))
    return rows[-7:]


def close_box(W):
    """The X at the right edge: the whole agent off (mic, speech and this bar)."""
    return (W - 44, 15, W - 16, 43)


def stop_box(W):
    return (W - 130, 15, W - 52, 43)


def mic_box(W, stoppable):
    """The Mic on/off switch: left of Stop while Stop shows, else left of the X."""
    right = stop_box(W)[0] - 8 if stoppable else close_box(W)[0] - 8
    return (right - 92, 15, right, 43)


def pointer_on(view, now):
    """Where the agent cursor goes, or None: while it works, and 2.5 s after it said what it would do."""
    p = view.get("point")
    if not p:
        return None
    if view.get("state") in SHOW_POINTER or now - float(view.get("t", 0)) < 2.5:
        return (int(p[0]), int(p[1]))
    return None


def selftest():
    assert ease(0) == 0 and ease(1) == 1 and 0.4 < ease(0.5) < 0.6
    assert title({"state": "listening", "t": 10, "now": 12.34})[0] == "Listening… 2.3 s"
    assert title({"state": "acting", "line": "Clicking Build Verse"}) == ("Working", "Clicking Build Verse")
    assert not visible({"state": "off", "transcript": []}, 0)
    assert visible({"state": "off", "pinned": True, "transcript": []}, 0)
    assert mic_box(600, True)[2] < stop_box(600)[0] and stop_box(600)[2] < close_box(600)[0]
    assert mic_box(600, False)[2] < close_box(600)[0] and close_box(600)[2] < 600  # the X never hides under Stop
    assert visible({"state": "off", "transcript": [{"who": "you", "text": "hi", "t": 95}]}, 100)
    assert wrap("aa bb cc", 5) == ["aa bb", "cc"]
    rows = bar_lines({"transcript": [{"who": "you", "text": "open the build menu", "t": 0},
                                     {"who": "ducky", "text": "On it.", "t": 1}]})
    assert rows == [("You", "open the build menu"), ("Ducky", "On it.")]
    assert bar_lines({"state": "listening", "partial": "open the", "transcript": []}) == [("You", "open the …")]
    assert bar_lines({"state": "done", "partial": "open the", "transcript": []}) == []
    assert pointer_on({"state": "acting", "point": [5, 6], "t": 0}, 100) == (5, 6)
    assert pointer_on({"state": "done", "point": [5, 6], "t": 0}, 100) is None
    print("hud selftest ok")


def rrect(c, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2,
           x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


def parent_alive(pid):
    if not pid:
        return True
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return bool(ok) and code.value == 259


def main(folder, parent):
    import tkinter as tk
    import tkinter.font as tkfont
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # physical pixels, the same as UI Automation's rects
    except Exception:
        pass
    u = ctypes.windll.user32
    root = tk.Tk()
    root.withdraw()

    def popup(click_through, alpha=1.0):
        w = tk.Toplevel(root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-transparentcolor", KEY)
        if alpha < 1:
            w.attributes("-alpha", alpha)
        w.config(bg=KEY)
        c = tk.Canvas(w, bg=KEY, highlightthickness=0)
        c.pack(fill="both", expand=True)
        w.update_idletasks()
        hwnd = int(w.wm_frame(), 16)
        ex = u.GetWindowLongW(hwnd, -20) | 0x80000 | 0x80 | 0x08000000  # layered, toolwindow, never activates
        if click_through:
            ex |= 0x20
        u.SetWindowLongW(hwnd, -20, ex)
        w.withdraw()
        return {"w": w, "c": c, "shown": False}

    def show(p, on):
        if on and not p["shown"]:
            p["w"].deiconify()
        elif not on and p["shown"]:
            p["w"].withdraw()
        p["shown"] = on

    f_head = tkfont.Font(family="Segoe UI Semibold", size=11)
    f_line = tkfont.Font(family="Segoe UI", size=10)
    f_small = tkfont.Font(family="Segoe UI", size=9)
    f_who = tkfont.Font(family="Segoe UI Semibold", size=9)
    sw = u.GetSystemMetrics(0)
    W = 600
    bar = popup(False, 0.96)
    cur = popup(True)
    cur["w"].geometry("440x140")
    box = popup(True)
    marks = [popup(True) for _ in range(6)]
    folder_stop = os.path.join(folder, "hud_stop")
    state = {"view": {}, "pos": None, "from": None, "to": None, "t0": 0.0, "arrived": 0.0, "stop_box": None,
             "mic_box": None, "last_parent": 0.0}

    def on_click(e):
        b, m, x = state["stop_box"], state["mic_box"], close_box(W)
        if x[0] <= e.x <= x[2] and x[1] <= e.y <= x[3]:
            with open(os.path.join(folder, "hud_mic"), "w") as fh:  # the plugin turns everything off
                fh.write("close")
        elif b and b[0] <= e.x <= b[2] and b[1] <= e.y <= b[3]:
            with open(folder_stop, "w") as fh:
                fh.write("1")
        elif m and m[0] <= e.x <= m[2] and m[1] <= e.y <= m[3]:
            with open(os.path.join(folder, "hud_mic"), "w") as fh:  # the plugin turns listening on / off
                fh.write("off" if state["view"].get("mic") else "on")

    bar["c"].bind("<Button-1>", on_click)

    def draw_bar(v, now):
        c = bar["c"]
        rows = bar_lines(v)
        H = 58 + (len(rows) * 19 + 10 if rows else 0)
        st = v.get("state", "off")
        # redraw only on change (or while it animates), resize only when the size changes: a layered
        # topmost window moved every frame makes the whole desktop lag
        sig = (st, v.get("line"), round(float(v.get("level", 0)), 2), bool(v.get("mic")), tuple(rows), H)
        if sig == state.get("sig") and st not in ANIMATED:
            return
        state["sig"] = sig
        geo = "%dx%d+%d+%d" % (W, H, (sw - W) // 2, 14)
        if geo != state.get("geo"):
            bar["w"].geometry(geo)
            state["geo"] = geo
        c.delete("all")
        rrect(c, 1, 1, W - 1, H - 1, 20, fill=BG, outline=EDGE, width=1)
        col = COLORS.get(st, MUTED)
        pulse = 0.5 + 0.5 * math.sin(now * 6)
        r = 9 + (v.get("level", 0) * 9 if st == "listening" else 0)
        if st in ("listening", "thinking", "speaking", "acting", "sending"):
            g = r + 4 + pulse * 4
            c.create_oval(30 - g, 29 - g, 30 + g, 29 + g, outline=col, width=2)
        c.create_oval(30 - r, 29 - r, 30 + r, 29 + r, fill=col, outline="")
        x = 56
        if st in ("listening", "ready") and v.get("mic"):  # the meter: you see it hears you
            for i in range(5):
                hgt = 4 + 18 * v.get("level", 0) * (0.55 + 0.45 * math.sin(now * 14 + i * 1.3))
                c.create_rectangle(x + i * 7, 29 - hgt / 2, x + i * 7 + 4, 29 + hgt / 2, fill=col, outline="")
            x += 44
        head, line = title(v)
        c.create_text(x, 29, text=head, anchor="w", fill=FG, font=f_head)
        lx = x + f_head.measure(head) + 10
        room = W - lx - (244 if st in STOPPABLE else 154)
        if line and room > 40:
            while line and f_line.measure(line) > room:
                line = line[:-2]
            c.create_text(lx, 29, text=line, anchor="w", fill=MUTED, font=f_line)
        state["stop_box"] = None
        mb = mic_box(W, st in STOPPABLE)
        on = bool(v.get("mic"))
        rrect(c, *mb, 13, fill="#0f2a1c" if on else "#24242c", outline="#22c55e" if on else EDGE)
        c.create_oval(mb[0] + 12, 25, mb[0] + 20, 33, fill="#22c55e" if on else MUTED, outline="")
        c.create_text(mb[0] + 54, 29, text="Mic on" if on else "Mic off", fill=FG if on else MUTED, font=f_line)
        state["mic_box"] = mb
        xb = close_box(W)
        rrect(c, *xb, 13, fill="#24242c", outline=EDGE)
        c.create_text((xb[0] + xb[2]) / 2, 29, text="✕", fill=MUTED, font=f_line)
        if st in STOPPABLE:
            b = stop_box(W)
            rrect(c, *b, 13, fill="#3b1a22", outline="#7f1d1d")
            c.create_text((b[0] + b[2]) / 2, 29, text="Stop", fill="#fca5a5", font=f_head)
            c.create_text((b[0] + b[2]) / 2, 50, text="Esc Esc", fill=MUTED, font=f_small)
            state["stop_box"] = b
        y = 66
        for who, text in rows:
            if who:
                c.create_text(20, y, text=who, anchor="w", fill=AGENT if who == "Ducky" else YOU, font=f_who)
            c.create_text(68, y, text=text, anchor="w", fill=FG if who != "You" else MUTED, font=f_line)
            y += 19

    def draw_pointer(v, now):
        target = pointer_on(v, now)
        if target is None:
            show(cur, False)
            show(box, False)
            state["pos"] = None
            return
        if target != state["to"]:
            start = state["pos"]
            if start is None:  # the agent cursor starts where the person's is
                p = ctypes.wintypes.POINT()
                u.GetCursorPos(ctypes.byref(p))
                start = (p.x, p.y)
            state.update({"from": start, "to": target, "t0": now, "arrived": 0.0})
        glide = max(0.05, float(v.get("glide_s", 0.35)))
        k = ease((now - state["t0"]) / glide)
        fx, fy = state["from"]
        tx, ty = state["to"]
        px, py = fx + (tx - fx) * k, fy + (ty - fy) * k
        state["pos"] = (px, py)
        if k >= 1 and not state["arrived"]:
            state["arrived"] = now
        c = cur["c"]
        c.delete("all")
        ox, oy = 40, 50
        if state["arrived"] and v.get("phase") == "click":
            a = (now - state["arrived"]) / 0.6
            if a < 1:
                rr = 6 + 30 * a
                c.create_oval(ox - rr, oy - rr, ox + rr, oy + rr, outline=AGENT, width=max(1, int(4 * (1 - a))))
        arrow = [ox, oy, ox, oy + 24, ox + 6, oy + 18, ox + 11, oy + 29, ox + 16, oy + 27, ox + 11, oy + 16, ox + 19, oy + 16]
        c.create_polygon(arrow, fill=AGENT, outline="#ffffff", width=2)
        label = str(v.get("target") or v.get("line") or "")[:40]
        if label:
            tw = f_small.measure(label) + 18
            rrect(c, ox + 22, oy + 22, ox + 22 + tw, oy + 44, 10, fill=AGENT, outline="")
            c.create_text(ox + 22 + tw / 2, oy + 33, text=label, fill="#ffffff", font=f_small)
        cur["w"].geometry("+%d+%d" % (int(px) - ox, int(py) - oy))
        show(cur, True)
        b = v.get("box")
        if b and len(b) == 4 and b[2] > 0 and b[3] > 0:
            pad = 6
            box["w"].geometry("%dx%d+%d+%d" % (b[2] + pad * 2, b[3] + pad * 2, b[0] - pad, b[1] - pad))
            xc = box["c"]
            xc.delete("all")
            rrect(xc, 2, 2, b[2] + pad * 2 - 2, b[3] + pad * 2 - 2, 8, fill=KEY, outline=AGENT, width=3)
            show(box, True)
        else:
            show(box, False)

    def draw_marks(v, now):
        ms = v.get("marks") or []
        for i, p in enumerate(marks):
            if i >= len(ms):
                show(p, False)
                continue
            m = ms[i]
            x, y, w, h = (list(m.get("box") or [0, 0, 0, 0]) + [0, 0, 0, 0])[:4]
            text = str(m.get("text") or "")
            tw = (f_line.measure(text) + 24) if text else 0
            ww, hh = max(w, 24) + tw + 24, max(h, 24) + 40
            c = p["c"]
            c.delete("all")
            if m.get("kind") == "box" and w > 0 and h > 0:
                rrect(c, 2, 2, w + 14, h + 14, 8, fill=KEY, outline=AGENT, width=3)
                lx, ly = 2, h + 18
            elif m.get("kind") == "point":
                g = 10 + 4 * (0.5 + 0.5 * math.sin(now * 5))
                c.create_oval(14 - g, 14 - g, 14 + g, 14 + g, outline=AGENT, width=3)
                c.create_oval(10, 10, 18, 18, fill=AGENT, outline="")
                lx, ly = 30, 2
            else:
                lx, ly = 2, 2
            if text:
                rrect(c, lx, ly, lx + tw, ly + 26, 12, fill=BG, outline=AGENT)
                c.create_text(lx + tw / 2, ly + 13, text=text, fill=FG, font=f_line)
            p["w"].geometry("%dx%d+%d+%d" % (ww + 30, hh, x - 8 if m.get("kind") == "box" else x - 14,
                                             y - 8 if m.get("kind") == "box" else y - 14))
            show(p, True)

    def tick():
        now = time.time()
        if os.path.exists(os.path.join(folder, "hud_quit")):
            root.destroy()
            return
        if now - state["last_parent"] > 1:
            state["last_parent"] = now
            if not parent_alive(parent):
                root.destroy()
                return
        try:
            with open(os.path.join(folder, "hud.json"), encoding="utf-8") as fh:
                state["view"] = json.load(fh)
        except (OSError, ValueError):
            pass
        v = dict(state["view"])
        v["now"] = now
        try:
            if visible(v, now):
                draw_bar(v, now)
                show(bar, True)
            else:
                show(bar, False)
            draw_pointer(v, now)
            draw_marks(v, now)
        except Exception as exc:
            sys.stderr.write("draw: %r\n" % (exc,))
            sys.stderr.flush()
        root.after(33, tick)

    root.after(10, tick)
    root.mainloop()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
        sys.exit(0)
    args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
    main(args.get("--dir", "."), int(args.get("--parent", "0") or 0))
'''
