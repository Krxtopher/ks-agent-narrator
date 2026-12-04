"""Kokoro: fast, fully offline TTS with a local ONNX model.

The model (about 350 MB) downloads on first use into ~/.cache/ks-agent-narrator/
kokoro. Synthesis runs in a warm daemon shared by every narrator on the
machine (see daemon.py), which streams raw PCM back sentence by sentence.
Where Unix sockets aren't available, the model runs inside this process.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator

from ks_agent_narrator import __version__, bus
from ks_agent_narrator.engines.base import PCM, AudioStream, EngineError, Problem, TagSupport, Voice, load_voice_file
from ks_agent_narrator.engines.kokoro import models
from ks_agent_narrator.engines.kokoro.protocol import END, ERROR

HERE = Path(__file__).resolve().parent
SAMPLE_RATE = 24000
START_TIMEOUT = 45.0  # first start loads the model; a cold disk can be slow
_VOICE_ID = re.compile(r"^[a-z][fm]_[a-z]+$")
# Kokoro voice ids start with a language letter.
LANGS = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it", "j": "ja",
         "p": "pt-br", "z": "cmn"}

SCHEMA: dict[str, dict[str, Any]] = {
    "voice": {"type": "string", "default": "random",
              "description": "random draws from the personality's voices each session; a voice key, name or Kokoro voice ID pins one"},
    "speed": {"type": "number", "default": 1.0, "min": 0.5, "max": 2.0, "description": "Speech speed"},
}

INSTALL = Problem("The Kokoro engine isn't installed.",
                  "Install ks-agent-narrator with the kokoro extra, e.g. "
                  "`uvx --from 'ks-agent-narrator[kokoro] @ git+...' ks-agent-narrator mcp`.")


def lang_for(voice_id: str) -> str:
    return LANGS.get(voice_id[:1], "en-us")


def socket_path() -> Path:
    override = os.environ.get("KS_AGENT_NARRATOR_KOKORO_SOCKET")
    if override:
        return Path(override).expanduser()
    path = models.model_dir() / "run" / "daemon.sock"
    if len(str(path)) < 100:  # Unix socket paths are limited to about 104 bytes
        return path
    digest = hashlib.sha1(str(path).encode()).hexdigest()[:10]
    return Path(tempfile.gettempdir()) / f"ks-agent-narrator-{os.getuid() if hasattr(os, 'getuid') else 0}" / f"{digest}.sock"


def _log_file() -> Path:
    return models.model_dir() / "daemon.log"


def _log_tail(lines: int = 3) -> str:
    try:
        text = _log_file().read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return " ".join(text[-lines:])


def _connect(timeout: float = 5.0) -> socket.socket | None:
    path = socket_path()
    if not path.exists():
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except OSError:
        sock.close()
        return None
    return sock


def _request(sock: socket.socket, payload: dict):
    """Send one request; return (header, buffered reader for what follows)."""
    sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
    reader = sock.makefile("rb")
    line = reader.readline(1 << 20)
    if not line:
        raise EngineError("Kokoro's daemon closed the connection without answering.")
    return json.loads(line.decode("utf-8")), reader


def ping() -> dict | None:
    sock = _connect()
    if sock is None:
        return None
    try:
        return _request(sock, {"op": "ping"})[0]
    except (OSError, ValueError, EngineError):
        return None
    finally:
        sock.close()


def stop_daemon(timeout: float = 5.0) -> bool:
    """Stop the running daemon. Returns True if one was running."""
    info = ping()
    if not info:
        return False
    pid = int(info.get("pid") or 0)
    if pid <= 0:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and bus.pid_alive(pid):
        time.sleep(0.1)
    return True


def _spawn() -> None:
    sock = socket_path()
    sock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    log = _log_file()
    try:
        if log.stat().st_size > 1_000_000:
            log.unlink()
    except OSError:
        pass
    args = [sys.executable, "-m", "ks_agent_narrator.engines.kokoro.daemon", "--socket", str(sock),
            "--model", str(models.path(models.MODEL)), "--voices", str(models.path(models.VOICES))]
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "start_new_session": True}
    with open(log, "a", encoding="utf-8") as err:
        subprocess.Popen(args, stderr=err, env=dict(os.environ), **kwargs)


_daemon_lock = threading.Lock()
_checked_version = False


def ensure_daemon(timeout: float = START_TIMEOUT) -> None:
    """Make sure a daemon of this version is listening. Raises EngineError."""
    global _checked_version
    with _daemon_lock:
        info = ping()
        if info and not _checked_version and info.get("version") != __version__:
            stop_daemon()  # left over from another ks-agent-narrator version
            info = None
        if info:
            _checked_version = True
            return
        _spawn()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.2)
            info = ping()
            if info:
                _checked_version = True
                return
        tail = _log_tail()
        raise EngineError("Kokoro's daemon didn't start." + (f" Its log says: {tail}" if tail else ""))


def _frames(sock: socket.socket, reader) -> Iterator[bytes]:
    def exact(n: int) -> bytes:
        buf = reader.read(n)
        if buf is None or len(buf) < n:
            raise EngineError("Kokoro's daemon stopped mid-line.")
        return buf

    try:
        while True:
            (size,) = struct.unpack(">I", exact(4))
            if size == END:
                return
            if size == ERROR:
                detail = json.loads(reader.readline(1 << 20).decode("utf-8") or "{}").get("detail", "unknown error")
                raise EngineError(f"Kokoro failed: {detail}")
            yield exact(size)
    except OSError as e:
        raise EngineError(f"Lost the connection to Kokoro's daemon ({type(e).__name__}).") from None
    finally:
        reader.close()
        sock.close()


# ─── In-process fallback (no Unix sockets, e.g. older Windows) ──────────────

_local = None
_local_lock = threading.Lock()


def _local_stream(text: str, voice: str, speed: float) -> Iterator[bytes]:
    global _local
    import asyncio

    import numpy as np

    with _local_lock:
        if _local is None:
            from kokoro_onnx import Kokoro

            _local = Kokoro(str(models.path(models.MODEL)), str(models.path(models.VOICES)))
        kokoro = _local
    chunks: list[bytes] = []

    async def run() -> None:
        async for samples, _ in kokoro.create_stream(text, voice=voice, speed=speed, lang=lang_for(voice)):
            chunks.append((np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())

    asyncio.run(run())
    yield from chunks


class KokoroEngine:
    name = "kokoro"
    default_voice = "bm_daniel"

    def settings_schema(self) -> dict[str, dict[str, Any]]:
        return SCHEMA

    def voices(self) -> list[Voice]:
        return load_voice_file(HERE / "voices.yaml")

    def voice_from_id(self, voice_id: str) -> Voice | None:
        for voice in self.voices():
            if voice.id == voice_id:
                return voice
        return Voice(id=voice_id) if _VOICE_ID.match(voice_id) else None

    def lookup_voice(self, voice_id: str) -> dict[str, Any]:
        """Kokoro ids spell out language, gender and name: "am_adam" is Adam,
        a male American voice."""
        if not _VOICE_ID.match(voice_id):
            return {}
        accents = {"a": "american", "b": "british"}
        return {k: v for k, v in {
            "key": voice_id, "name": voice_id[3:].capitalize(),
            "gender": {"f": "female", "m": "male"}.get(voice_id[1]),
            "accent": accents.get(voice_id[0]),
        }.items() if v}

    def tag_support(self, settings: dict[str, Any]) -> TagSupport:
        return TagSupport("strip", "Kokoro reads bracketed words aloud")

    def steering(self, settings: dict[str, Any]) -> str:
        return (HERE / "steering.md").read_text(encoding="utf-8")

    def preflight(self, settings: dict[str, Any], *, live: bool) -> list[Problem]:
        if importlib.util.find_spec("kokoro_onnx") is None:
            return [INSTALL]
        if not models.ready():
            if not live:
                return [Problem("Kokoro's voice model isn't downloaded yet (about 350 MB).",
                                "Run `ks-agent-narrate kokoro download`, or start the narrator once from an MCP client.")]
            state = models.start_download()
            if state == "unavailable":
                return [INSTALL]
            error = models.last_error()
            if error and state != "started":
                return [Problem(f"Downloading Kokoro's voice model failed: {error}",
                                "Check the network connection, then call narrator_start again to retry.")]
            return [Problem(f"Kokoro is downloading its voice model ({models.progress()}). This happens once.",
                            "Tell the user, then call narrator_start again in a minute or so.", retry=True)]
        if live and hasattr(socket, "AF_UNIX"):
            try:
                ensure_daemon()
            except EngineError as e:
                return [Problem(str(e), "Try `ks-agent-narrate kokoro stop`, then call narrator_start again.")]
        return []

    def synthesize(self, text: str, voice: Voice, settings: dict[str, Any]) -> AudioStream:
        if importlib.util.find_spec("kokoro_onnx") is None:
            raise EngineError("The Kokoro engine isn't installed (missing the kokoro extra).")
        if not models.ready():
            raise EngineError("Kokoro's voice model isn't downloaded yet. Call narrator_start to fetch it.")
        try:
            speed = min(2.0, max(0.5, float(settings.get("speed") or 1.0)))
        except (TypeError, ValueError):
            speed = 1.0
        if not hasattr(socket, "AF_UNIX"):
            return AudioStream(format=PCM, chunks=_local_stream(text, voice.id, speed),
                               sample_rate=SAMPLE_RATE, channels=1)
        request = {"op": "speak", "text": text, "voice": voice.id, "speed": speed, "lang": lang_for(voice.id)}
        for attempt in (1, 2):
            sock = _connect(timeout=60.0)
            if sock is None:
                ensure_daemon()
                sock = _connect(timeout=60.0)
            if sock is None:
                raise EngineError("Couldn't connect to Kokoro's daemon.")
            try:
                header, reader = _request(sock, request)
            except (OSError, ValueError, EngineError):
                sock.close()
                if attempt == 2:
                    raise EngineError("Kokoro's daemon didn't answer.") from None
                stop_daemon()
                continue
            if header.get("status") != "ok":
                sock.close()
                raise EngineError(str(header.get("detail") or "Kokoro failed."))
            sock.settimeout(60.0)
            return AudioStream(format=PCM, chunks=_frames(sock, reader),
                               sample_rate=int(header.get("sample_rate") or SAMPLE_RATE),
                               channels=int(header.get("channels") or 1))
        raise EngineError("Kokoro's daemon didn't answer.")
