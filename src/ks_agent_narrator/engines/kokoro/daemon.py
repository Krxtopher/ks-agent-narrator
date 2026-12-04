"""Kokoro's warm daemon: loads the model once and synthesizes for every
narrator on the machine, so no line pays the model's load time.

It listens on a Unix domain socket inside a folder only the user can open
(0700), never on a network port. It exits after IDLE_TIMEOUT without
requests. One daemon runs per socket: a second one exits at once.

Protocol: the client sends one JSON line, e.g.
    {"op": "speak", "text": "Hi.", "voice": "af_bella", "speed": 1.0, "lang": "en-us"}
    {"op": "ping"}
and gets one JSON header line back:
    {"status": "ok", "version": "...", "sample_rate": 24000, "channels": 1}
    {"status": "error", "detail": "..."}
For "speak", the header is followed by frames: a 4-byte big-endian length
and that many bytes of pcm_s16le audio. Length 0 ends the stream;
0xFFFFFFFF is followed by one JSON error line.

Run: python -m ks_agent_narrator.engines.kokoro.daemon --socket PATH
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import struct
import sys
import threading
import time
from pathlib import Path

from ks_agent_narrator import __version__
from ks_agent_narrator.engines.kokoro.protocol import END, ERROR, PROTOCOL, read_line

IDLE_TIMEOUT = 600.0

_last_activity = time.monotonic()
_busy = 0
_busy_lock = threading.Lock()
_synth_lock = threading.Lock()
_stop = threading.Event()


def log(msg: str) -> None:
    print(f"[ks-agent-narrator kokoro daemon {os.getpid()}] {msg}", file=sys.stderr, flush=True)


def _touch(delta: int = 0) -> None:
    global _last_activity, _busy
    with _busy_lock:
        _busy += delta
        _last_activity = time.monotonic()


def _send_json(conn: socket.socket, obj: dict) -> None:
    conn.sendall((json.dumps(obj) + "\n").encode("utf-8"))


def _to_pcm(samples) -> bytes:
    import numpy as np

    return (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


class Server:
    def __init__(self, kokoro) -> None:
        self.kokoro = kokoro
        self.voice_names = set(kokoro.get_voices())

    def handle(self, conn: socket.socket) -> None:
        _touch(+1)
        try:
            conn.settimeout(30.0)
            request = json.loads(read_line(conn).decode("utf-8") or "{}")
            op = request.get("op")
            header = {"status": "ok", "version": __version__, "protocol": PROTOCOL,
                      "sample_rate": 24000, "channels": 1, "pid": os.getpid()}
            if op == "ping":
                _send_json(conn, header)
                return
            if op != "speak":
                _send_json(conn, {"status": "error", "detail": f"unknown op {op!r}"})
                return
            text = str(request.get("text") or "").strip()
            voice = str(request.get("voice") or "")
            if voice not in self.voice_names:
                _send_json(conn, {"status": "error", "detail": f"Kokoro has no voice {voice!r}."})
                return
            try:
                speed = min(2.0, max(0.5, float(request.get("speed") or 1.0)))
            except (TypeError, ValueError):
                speed = 1.0
            _send_json(conn, header)
            conn.settimeout(None)
            if text:
                self._stream(conn, text, voice, speed, str(request.get("lang") or "en-us"))
            conn.sendall(struct.pack(">I", END))
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client stopped listening (narrator_stop): just drop the line
        except Exception as e:
            log(f"request failed: {e!r}")
            try:
                conn.sendall(struct.pack(">I", ERROR))
                _send_json(conn, {"status": "error", "detail": f"{type(e).__name__}: {e}"})
            except OSError:
                pass
        finally:
            conn.close()
            _touch(-1)

    def _stream(self, conn: socket.socket, text: str, voice: str, speed: float, lang: str) -> None:
        """Synthesize sentence batches and send each as soon as it's ready."""

        async def run() -> None:
            async for samples, _rate in self.kokoro.create_stream(text, voice=voice, speed=speed, lang=lang):
                pcm = _to_pcm(samples)
                conn.sendall(struct.pack(">I", len(pcm)) + pcm)
                _touch()

        with _synth_lock:  # one synthesis at a time; ONNX already uses every core
            asyncio.run(run())


def _watchdog() -> None:
    while not _stop.wait(5.0):
        with _busy_lock:
            idle = _busy == 0 and time.monotonic() - _last_activity > IDLE_TIMEOUT
        if idle:
            log("idle, exiting")
            _stop.set()


def _lock(path: Path):
    """Hold an exclusive lock for the daemon's life; None if another has it."""
    fh = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def serve(sock_path: Path, model: Path, voices: Path) -> int:
    folder = sock_path.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    lock = _lock(sock_path.with_suffix(".lock"))
    if lock is None:
        log("another daemon is running")
        return 0
    from kokoro_onnx import Kokoro

    started = time.monotonic()
    kokoro = Kokoro(str(model), str(voices))
    server = Server(kokoro)
    log(f"model loaded in {time.monotonic() - started:.1f}s")
    try:
        sock_path.unlink()
    except FileNotFoundError:
        pass
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)  # the socket file itself is 0600
    try:
        listener.bind(str(sock_path))
    finally:
        os.umask(old_umask)
    listener.listen(8)
    listener.settimeout(1.0)
    sock_path.with_suffix(".pid").write_text(str(os.getpid()))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: _stop.set())
    _touch()
    threading.Thread(target=_watchdog, daemon=True).start()
    log(f"listening on {sock_path}")
    try:
        while not _stop.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=server.handle, args=(conn,), daemon=True).start()
    finally:
        listener.close()
        for p in (sock_path, sock_path.with_suffix(".pid")):
            try:
                p.unlink()
            except OSError:
                pass
        lock.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="ks-agent-narrator's Kokoro daemon")
    p.add_argument("--socket", required=True, type=Path)
    p.add_argument("--model", required=True, type=Path)
    p.add_argument("--voices", required=True, type=Path)
    args = p.parse_args(argv)
    return serve(args.socket, args.model, args.voices)


if __name__ == "__main__":
    sys.exit(main())
