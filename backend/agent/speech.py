"""Fast offline speech for the voice agent: its own small whisper.cpp server on 127.0.0.1.

Ducky's dictation model (large-v3-turbo on the CPU) takes 15-30 s a phrase and Ducky cuts every
request at 30 s, so a voice turn waited, timed out and retried. This one is the small English model
(about 60 MB, about a second a phrase on 4 threads), set up once in the plugin's own folder and
asked directly, with no 30 s cut. Downloads are pinned and checked by size and SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

RUNTIME_URL = "https://github.com/ggml-org/whisper.cpp/releases/download/v1.9.2/whisper-bin-x64.zip"
RUNTIME_SHA = "49dcc16de826f20bd53d44f947a1ae49dfa81f86cad67a64d80820cb192d674a"
RUNTIME_BYTES = 8_194_445
MODEL = "ggml-base.en-q5_1.bin"
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/" + MODEL
MODEL_SHA = "4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f"
MODEL_BYTES = 59_721_011
# Silero voice detection inside the server: noise and silence are skipped (0.3 s, not 2-20 s of made-up words)
VAD = "ggml-silero-v5.1.2.bin"
VAD_URL = "https://huggingface.co/ggml-org/whisper-vad/resolve/9ffd54a1e1ee413ddf265af9913beaf518d1639b/" + VAD
VAD_SHA = "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf"
VAD_BYTES = 885_098
SERVER = "whisper-server.exe"
NEED = (SERVER, "whisper.dll", "ggml.dll", "ggml-base.dll", "ggml-cpu-x64.dll")
SETUP_MB = (RUNTIME_BYTES + MODEL_BYTES + VAD_BYTES) // 1_000_000
LOAD_S = 30  # the small model loads in a few seconds even from a cold disk
WARM_S = 120  # the very first pass on a busy PC (a game running) can take a minute; later ones take 1-3 s
TURN_S = 45  # a phrase on a warm server; past it the server is stuck and starts fresh
WARMUP = Path(__file__).with_name("warmup.wav")  # 'Hello there.' at 16 kHz: warms the model before your first turn
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never through a system proxy


def ready(root: Path) -> bool:
    root = Path(root)
    m, v = root / MODEL, root / VAD
    return (m.is_file() and m.stat().st_size == MODEL_BYTES and v.is_file() and v.stat().st_size == VAD_BYTES
            and all((root / n).is_file() for n in NEED))


def threads() -> int:
    """Half the cores, at most 4: fast enough for speech, and the rest of the PC stays smooth."""
    return max(2, min(4, (os.cpu_count() or 4) // 2))


def clean(text: str) -> str:
    """Whisper's marks for silence or noise ([BLANK_AUDIO], (music)) are not words."""
    s = " ".join(str(text or "").split())
    while s and ((s[0] == "[" and "]" in s) or (s[0] == "(" and ")" in s)):
        s = s[s.index("]" if s[0] == "[" else ")") + 1:].strip()
    return s


def multipart(boundary: str, wav: bytes, fields: dict) -> bytes:
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="talk.wav"\r\n'
             f"Content-Type: audio/wav\r\n\r\n").encode()
    return body + wav + f"\r\n--{boundary}--\r\n".encode()


def _download(url: str, target: Path, size: int, sha: str, progress, done_before: int, total: int) -> None:
    part = target.with_suffix(target.suffix + ".part")
    digest, got = hashlib.sha256(), 0
    with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as out:
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            got += len(chunk)
            if got > size:
                raise RuntimeError("Unexpected download size.")
            digest.update(chunk)
            out.write(chunk)
            progress((done_before + got) / total)
    if got != size or digest.hexdigest() != sha:
        part.unlink(missing_ok=True)
        raise RuntimeError("The speech download didn't verify; it tries again next time.")
    os.replace(part, target)


def install(root: Path, progress=lambda share: None) -> None:
    """The server and the model into root (about 68 MB, once). progress(0..1) as it downloads."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    total = RUNTIME_BYTES + MODEL_BYTES + VAD_BYTES
    if not all((root / n).is_file() for n in NEED):
        zpath = root / "runtime.zip"
        _download(RUNTIME_URL, zpath, RUNTIME_BYTES, RUNTIME_SHA, progress, 0, total)
        with zipfile.ZipFile(zpath) as z:
            for name in z.namelist():
                base = name.rsplit("/", 1)[-1]
                if name.startswith("Release/") and (base in NEED or (base.startswith("ggml-cpu-") and base.endswith(".dll"))):
                    (root / base).write_bytes(z.read(name))
        zpath.unlink(missing_ok=True)
    m = root / MODEL
    if not (m.is_file() and m.stat().st_size == MODEL_BYTES):
        _download(MODEL_URL, m, MODEL_BYTES, MODEL_SHA, progress, RUNTIME_BYTES, total)
    v = root / VAD
    if not (v.is_file() and v.stat().st_size == VAD_BYTES):
        _download(VAD_URL, v, VAD_BYTES, VAD_SHA, progress, RUNTIME_BYTES + MODEL_BYTES, total)
    progress(1.0)


def _kill_with_us(proc: subprocess.Popen) -> None:
    """A Windows job that ends the server when Ducky ends, even if Ducky crashes."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.OpenProcess.restype = wintypes.HANDLE

    class LIMITS(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", wintypes.DWORD), ("c", ctypes.c_size_t),
                    ("d", ctypes.c_size_t), ("e", wintypes.DWORD), ("f", ctypes.c_size_t), ("g", wintypes.DWORD),
                    ("h", wintypes.DWORD)]

    class EXT(ctypes.Structure):
        _fields_ = [("basic", LIMITS), ("io", ctypes.c_uint64 * 6), ("pm", ctypes.c_size_t), ("jm", ctypes.c_size_t),
                    ("ppm", ctypes.c_size_t), ("pjm", ctypes.c_size_t)]

    job = k.CreateJobObjectW(None, None)
    info = EXT()
    info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
    h = k.OpenProcess(0x0101, False, proc.pid)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
    if h:
        k.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(h))
        k.CloseHandle(wintypes.HANDLE(h))
    proc._handmouse_job = job  # the handle stays open while Ducky runs


class Server:
    """One warm server; transcribe() starts it when needed. Requests go one at a time."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.start_lock = threading.Lock()
        self.ask_lock = threading.Lock()
        self.warm = False  # one real pass done: turns now take seconds

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> int:
        with self.start_lock:
            if self.running():
                return self.port
            if not ready(self.root):
                raise RuntimeError("Fast speech isn't set up yet.")
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            proc = subprocess.Popen(
                [str(self.root / SERVER), "-m", str(self.root / MODEL), "--vad", "-vm", str(self.root / VAD),
                 "--host", "127.0.0.1", "--port", str(port), "-t", str(threads()), "-l", "en", "-nt"],
                cwd=str(self.root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # normal priority: a busy PC starves a lower one
            _kill_with_us(proc)
            deadline = time.monotonic() + LOAD_S
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"The speech server stopped while loading ({proc.returncode}).")
                try:
                    with LOCAL.open(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                        if r.status == 200:
                            self.proc, self.port = proc, port
                            return port
                except OSError:
                    pass
                time.sleep(0.15)
            proc.kill()
            raise RuntimeError("The speech server took too long to load.")

    def warm_up(self) -> None:
        """The slow first pass now, on a short clip, so the person's first turn is quick."""
        if not self.warm:
            self.transcribe(WARMUP.read_bytes(), timeout=WARM_S)

    def transcribe(self, wav: bytes, timeout: float = 0.0) -> str:
        port = self.start()
        timeout = timeout or (TURN_S if self.warm else WARM_S)
        bd = "hm" + uuid.uuid4().hex
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/inference",
            multipart(bd, wav, {"response_format": "json", "temperature": "0.0"}),
            {"Content-Type": f"multipart/form-data; boundary={bd}"})
        with self.ask_lock:
            try:
                with LOCAL.open(req, timeout=timeout) as r:
                    out = json.loads(r.read().decode("utf-8", "replace") or "{}")
            except OSError:
                if self.running():
                    self.stop()  # stuck past the cut: the next phrase starts a fresh one
                raise
        self.warm = True
        if out.get("error"):
            raise RuntimeError(str(out["error"])[:200])
        return clean(out.get("text", ""))

    def stop(self) -> None:
        p, self.proc, self.warm = self.proc, None, False
        if p is not None and p.poll() is None:
            p.kill()
