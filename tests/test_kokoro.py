from __future__ import annotations

import hashlib
import os
import shutil
import socket
import tempfile
import threading
from pathlib import Path

import httpx
import numpy as np
import pytest

from ks_agent_narrator.engines import get
from ks_agent_narrator.engines.base import PCM, EngineError, Voice
from ks_agent_narrator.engines.kokoro import daemon, engine as kk, models


class FakeKokoro:
    """Stands in for kokoro_onnx.Kokoro: two "sentences" of a ramp."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = []

    def get_voices(self):
        return ["af_bella", "bm_daniel"]

    async def create_stream(self, text, voice, speed, lang):
        self.calls.append((text, voice, speed, lang))
        yield np.linspace(-0.5, 0.5, 240, dtype=np.float32), 24000
        if self.fail:
            raise RuntimeError("onnx exploded")
        yield np.zeros(120, dtype=np.float32), 24000


def serve_once(server, request: bytes) -> socket.socket:
    a, b = socket.socketpair()
    threading.Thread(target=server.handle, args=(b,), daemon=True).start()
    a.sendall(request)
    return a


def test_catalog_and_ids():
    e = get("kokoro")
    voices = e.voices()
    assert len(voices) == 26 and all(v.gender in ("male", "female") for v in voices)
    assert e.voice_from_id("am_adam").id == "am_adam"
    assert e.voice_from_id("Am Adam") is None
    assert kk.lang_for("bf_emma") == "en-gb" and kk.lang_for("af_bella") == "en-us" and kk.lang_for("zf_x") == "cmn"
    assert e.lookup_voice("bm_lewis") == {"key": "bm_lewis", "name": "Lewis", "gender": "male", "accent": "british"}
    assert e.tag_support({}).mode == "strip"
    assert "square brackets" in e.steering({})


def test_daemon_streams_pcm_frames():
    fake = FakeKokoro()
    server = daemon.Server(fake)
    sock = serve_once(server, b'{"op": "speak", "text": "Hi there.", "voice": "bm_daniel", "speed": 9, "lang": "en-gb"}\n')
    reader = sock.makefile("rb")
    header = __import__("json").loads(reader.readline())
    assert header["status"] == "ok" and header["sample_rate"] == 24000
    frames = list(kk._frames(sock, reader))
    assert [len(f) for f in frames] == [480, 240]
    assert np.frombuffer(frames[0], dtype="<i2")[0] == -16383
    assert fake.calls == [("Hi there.", "bm_daniel", 2.0, "en-gb")]  # speed clamped


def test_daemon_errors():
    server = daemon.Server(FakeKokoro(fail=True))
    reader_of = lambda s: s.makefile("rb")  # noqa: E731
    s = serve_once(server, b'{"op": "speak", "text": "x", "voice": "nope"}\n')
    assert b"no voice" in reader_of(s).readline()
    s = serve_once(server, b'{"op": "speak", "text": "Hi.", "voice": "af_bella"}\n')
    r = reader_of(s)
    r.readline()
    with pytest.raises(EngineError, match="onnx exploded"):
        list(kk._frames(s, r))
    s = serve_once(server, b'{"op": "ping"}\n')
    assert b'"pid"' in reader_of(s).readline()


def test_socket_path_stays_short(monkeypatch, tmp_path):
    monkeypatch.setenv("KS_AGENT_NARRATOR_KOKORO_DIR", str(tmp_path / ("x" * 120)))
    p = kk.socket_path()
    assert len(str(p)) < 104 and p.suffix == ".sock"
    monkeypatch.setenv("KS_AGENT_NARRATOR_KOKORO_SOCKET", "/tmp/k.sock")
    assert str(kk.socket_path()) == "/tmp/k.sock"


@pytest.fixture
def tiny_models(monkeypatch, tmp_path):
    """Swap the real 350 MB files for two tiny ones served by a mock GitHub."""
    blobs = {"m.onnx": b"model-bytes" * 100, "v.bin": b"voice-bytes" * 10}
    files = tuple(models.ModelFile(n, len(b), hashlib.sha256(b).hexdigest()) for n, b in blobs.items())
    monkeypatch.setattr(models, "FILES", files)
    monkeypatch.setattr(models, "MODEL", files[0])
    monkeypatch.setattr(models, "VOICES", files[1])
    monkeypatch.setattr(models, "TOTAL", sum(f.size for f in files))
    monkeypatch.setenv("KS_AGENT_NARRATOR_KOKORO_DIR", str(tmp_path / "kokoro"))
    state = {"corrupt": False, "requests": []}

    def handler(request):
        state["requests"].append(request)
        body = blobs[request.url.path.rsplit("/", 1)[1]]
        if state["corrupt"]:
            body = body[:-1] + b"!"
        return httpx.Response(200, content=body)

    transport = httpx.MockTransport(handler)
    real = httpx.Client
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kw: real(
        transport=transport, follow_redirects=True).stream(method, url, headers=kw.get("headers")))
    return state


def test_download_verifies_and_is_ready(tiny_models):
    assert not models.ready()
    models.download_blocking(interval=0.01)
    assert models.ready() and models.progress().startswith("100%")
    assert not models._lock_file().exists()
    assert sorted(p.name for p in models.model_dir().iterdir()) == [".verified.json", "m.onnx", "v.bin"]


def test_download_rejects_a_bad_checksum(tiny_models):
    tiny_models["corrupt"] = True
    with pytest.raises(RuntimeError, match="checksum"):
        models.download_blocking(interval=0.01)
    assert not models.ready()
    assert not any(p.suffix == ".part" for p in models.model_dir().iterdir())


def test_another_narrator_holds_the_download(tiny_models):
    models.model_dir().mkdir(parents=True)
    models._lock_file().write_text(str(os.getppid()))  # a live process that isn't us
    assert models.start_download() == "running"


def test_preflight_starts_the_download_and_asks_to_retry(tiny_models, monkeypatch):
    gate = threading.Event()
    real_fetch = models._fetch
    monkeypatch.setattr(models, "_fetch", lambda f: (gate.wait(5), real_fetch(f)))
    problems = get("kokoro").preflight({}, live=True)
    assert len(problems) == 1 and problems[0].retry and "downloading" in problems[0].summary
    offline = get("kokoro").preflight({}, live=False)
    assert "ks-agent-narrate kokoro download" in offline[0].fix and not offline[0].retry
    gate.set()
    models._thread.join(5)
    assert models.ready()


def test_synthesize_needs_the_model(tiny_models):
    with pytest.raises(EngineError, match="isn't downloaded"):
        get("kokoro").synthesize("Hi.", Voice(id="af_bella"), {})


def test_synthesize_talks_to_a_running_daemon(tiny_models, monkeypatch, tmp_path):
    models.download_blocking(interval=0.01)
    short = tempfile.mkdtemp(prefix="ksn-", dir="/tmp")  # Unix socket paths must be short
    path = Path(short) / "d.sock"
    monkeypatch.setenv("KS_AGENT_NARRATOR_KOKORO_SOCKET", str(path))
    server = daemon.Server(FakeKokoro())
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(4)

    def accept():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=server.handle, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    monkeypatch.setattr(kk, "_checked_version", True)
    stream = get("kokoro").synthesize("Hello.", Voice(id="bm_daniel"), {"speed": 1.2})
    assert stream.format == PCM and stream.sample_rate == 24000 and stream.channels == 1
    assert sum(len(c) for c in stream.chunks) == 720
    assert kk.ping()["status"] == "ok"
    listener.close()
    shutil.rmtree(short, ignore_errors=True)
