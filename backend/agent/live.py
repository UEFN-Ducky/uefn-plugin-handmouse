"""Live conversation: talk with the agent out loud while a Ducky chat agent does the work.

A turn: your words go to Ducky's own voice lane (its fast voice model), which answers at once or says
one line and hands the turn to the 'Hand Mouse voice' chat. While that chat's agent works, its new
sentences and tool steps are read from the chat (ducky_read_chat), spoken, and shown on the bar.
Speech is Ducky's own Windows voice; the mic pauses while it speaks so it never hears itself.
"""

from __future__ import annotations

import base64
import os
import queue
import re
import sys
import tempfile
import threading
import time

STOP_RE = re.compile(r"^(?:ok(?:ay)?[,\s]+)?(?:please\s+)?(?:stop|cancel|halt|abort)"
                     r"(?:\s+(?:it|that|this|now|please|the run|everything))*[\s.!]*$", re.I)
_SENT_END = re.compile(r"(?<=[.!?])\s+")
FOLLOW_POLL_S = 0.8
FOLLOW_IDLE_S = 25  # no new words or steps this long after the last one: the agent is done
SPOKEN_TOOLS = {  # tool -> what is said while it runs ('' = stay quiet; the bar shows these)
    "workspace_compile_verse": "Building Verse.",
    "handmouse_agent_look": "",
    "handmouse_agent_elements": "",
    "handmouse_agent_act": "",
    "handmouse_agent_show": "",
    "handmouse_agent_pointed": "",
    "web_search": "Searching the web.",
    "web_fetch": "Reading a page.",
    "uefn_window_capture": "Looking at UEFN.",
    "uefn_popups": "Checking for popups.",
}
QUIET_PREFIXES = ("ducky_plan_", "skill_", "ducky_get_", "ToolSearch", "project_memory_", "ducky_rename")


def is_stop(text: str) -> bool:
    return bool(STOP_RE.match((text or "").strip()))


def plain(text: str) -> str:
    """Markdown -> words worth saying: no code, tables, links or symbols."""
    t = re.sub(r"```.*?(```|$)", " ", str(text or ""), flags=re.S)
    keep = []
    for line in t.splitlines():
        s = line.strip()
        if not s or s.startswith("|") or s.startswith(">") and "[!" in s:
            continue
        s = re.sub(r"^#+\s*|^[-*]\s+|^\d+\.\s+|^>\s*", "", s)
        keep.append(s)
    t = " ".join(keep)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)  # [label](link) -> label
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"[*_~#]+", "", t)
    return " ".join(t.split())


def pull_sentences(buf: str, force: bool = False) -> tuple[list[str], str]:
    """Whole sentences out of a growing reply; the unfinished tail stays unless force."""
    parts = [p for p in _SENT_END.split(buf) if p.strip()]
    if not parts:
        return [], ""
    if force:
        return [p.strip() for p in parts], ""
    return [p.strip() for p in parts[:-1]], parts[-1]


def tool_line(name: str) -> str:
    name = str(name or "")
    if name in SPOKEN_TOOLS:
        return SPOKEN_TOOLS[name]
    if name.startswith(QUIET_PREFIXES):
        return ""
    words = re.sub(r"^(mcp__\w+?__|ducky_|workspace_|uefn_)", "", name).replace("_", " ").strip()
    return f"Using {words}." if words else ""


def recent_pairs(rows: list[dict], n: int = 6) -> list[tuple[str, str]]:
    out = [(r["role"], plain(r.get("content", ""))) for r in rows if r.get("role") in ("user", "assistant")]
    return [(r, t) for r, t in out if t][-n:]


class Follower:
    """Diffs ducky_read_chat rows: new assistant sentences and new tool steps since start()."""

    def __init__(self):
        self.seen: set = set()
        self.said: dict = {}  # assistant row key -> characters already turned into sentences
        self.last_change = time.time()

    @staticmethod
    def key(r: dict) -> tuple:
        return (r.get("role"), r.get("ts"), r.get("name"))

    def start(self, rows: list[dict]) -> None:
        self.seen = {self.key(r) for r in rows}
        self.said = {self.key(r): len(plain(r.get("content", ""))) for r in rows if r.get("role") == "assistant"}
        self.last_change = time.time()

    def step(self, rows: list[dict], now: float | None = None) -> list[tuple[str, str]]:
        """-> [("say", sentence) | ("tool", line)] new since the last step."""
        now = time.time() if now is None else now
        events = []
        for i, r in enumerate(rows):
            k = self.key(r)
            if r.get("role") == "tool":
                if k not in self.seen:
                    self.seen.add(k)
                    self.last_change = now
                    line = tool_line(r.get("name", ""))
                    if line:
                        events.append(("tool", line))
                continue
            if r.get("role") != "assistant":
                self.seen.add(k)
                continue
            text = plain(r.get("content", ""))
            done = self.said.get(k, 0)
            if len(text) <= done:
                self.seen.add(k)
                continue
            final = i < len(rows) - 1  # a later row exists: this reply is finished
            sents, rest = pull_sentences(text[done:], force=final)
            used = len(text) - len(rest) if not final else len(text)
            if sents:
                self.said[k] = used
                self.last_change = now
                events += [("say", s) for s in sents]
            self.seen.add(k)
        return events

    def idle(self, now: float | None = None) -> bool:
        return ((time.time() if now is None else now) - self.last_change) > FOLLOW_IDLE_S


class Speaker:
    """One line at a time in Ducky's Windows voice. on_speaking(True/False) pauses the mic around it."""

    def __init__(self, synth, on_speaking=None, voice: str = ""):
        self.synth, self.on_speaking, self.voice = synth, on_speaking, voice
        self.q: queue.Queue = queue.Queue()
        self.cut = threading.Event()
        self.busy = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="handmouse-agent-voice")
        self.thread.start()

    def say(self, text: str) -> None:
        line = " ".join(str(text or "").split())
        if line:
            self.q.put(line)

    def hush(self) -> None:
        """Stop speaking now and drop what was queued (the person talks over it, or Stop)."""
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        self.cut.set()
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(None, winsound.SND_PURGE)

    def _play(self, wav: bytes) -> None:
        import wave
        import winsound
        fd, path = tempfile.mkstemp(suffix=".wav", prefix="hm-voice-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(wav)
            with wave.open(path) as w:
                secs = w.getnframes() / float(w.getframerate() or 1)
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            end = time.monotonic() + secs + 0.1
            while time.monotonic() < end and not self.cut.is_set():
                time.sleep(0.03)
            if self.cut.is_set():
                winsound.PlaySound(None, winsound.SND_PURGE)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _run(self) -> None:
        while True:
            line = self.q.get()
            self.cut.clear()
            try:
                out = self.synth(line, self.voice) or {}
                if not out.get("ok") or self.cut.is_set():
                    continue
                self.busy = True
                if self.on_speaking:
                    self.on_speaking(True, line)
                self._play(base64.b64decode(out["audio_base64"]))
            except Exception:  # a line that can't be spoken is still on the bar
                pass
            finally:
                if self.busy:
                    self.busy = False
                    if self.on_speaking and self.q.empty():
                        self.on_speaking(False, "")
