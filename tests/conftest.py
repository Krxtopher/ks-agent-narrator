from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))


def isolated_env(tmp: Path) -> dict[str, str]:
    """Variables that point ks-agent-narrator at temp folders, the fake engine and the fake player."""
    (tmp / "config").mkdir(exist_ok=True)
    (tmp / "config" / "config.yaml").write_text("engine: fake\npersonality: sassy-assistant\n")
    return {
        "KS_AGENT_NARRATOR_CONFIG_DIR": str(tmp / "config"),
        "KS_AGENT_NARRATOR_CACHE_DIR": str(tmp / "cache"),
        "KS_AGENT_NARRATOR_NO_SHELL_ENV": "1",
        "KS_AGENT_NARRATOR_KOKORO_DIR": str(tmp / "kokoro"),
        "KS_AGENT_NARRATOR_KOKORO_RELEASE": "http://127.0.0.1:9/nowhere",
        "KS_AGENT_NARRATOR_EXTRA_ENGINES": "fake=fakes:FakeEngine,fakepcm=fakes:FakePcmEngine",
        "KS_AGENT_NARRATOR_PLAYER": f"{sys.executable} {TESTS / 'fake_player.py'}",
        "FAKE_PLAYER_LOG": str(tmp / "played.jsonl"),
        "KS_AGENT_NARRATOR_SECURITY": f"{sys.executable} {TESTS / 'fake_security.py'}",  # never the real Keychain
        "FAKE_KEYCHAIN": str(tmp / "keychain.json"),
        "KS_AGENT_NARRATOR_SETUP_PASS_ENV": "FAKE_PLAYER_LOG,FAKE_KEYCHAIN,PYTHONPATH,FAKE_ENGINE_BROKEN",
        "PYTHONPATH": os.pathsep.join([str(TESTS), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep),
    }


@pytest.fixture
def iso(tmp_path, monkeypatch):
    for key, value in isolated_env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.delenv("KS_AGENT_NARRATOR_ENGINE", raising=False)
    monkeypatch.delenv("KS_AGENT_NARRATOR_BUS_DIR", raising=False)
    from ks_agent_narrator import credentials

    credentials._cache.clear()
    return tmp_path


def played(tmp: Path) -> list[str]:
    log = tmp / "played.jsonl"
    if not log.exists():
        return []
    return [json.loads(line)["played"] for line in log.read_text().splitlines() if line.strip()]


def wait_for(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


def make_music(path: Path, seconds: float = 1.0, rate: int = 22050) -> Path:
    """A short stereo WAV music bed for cold open tests."""
    import numpy as np
    import soundfile as sf

    t = np.arange(int(seconds * rate)) / rate
    tone = 0.3 * np.sin(2 * np.pi * 220 * t)
    sf.write(str(path), np.stack([tone, tone], axis=1), rate)
    return path


def add_cold_open_personality(config_dir: Path, name: str = "radio", extra: str = "") -> Path:
    d = config_dir / "personalities" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "personality.md").write_text("Speak like a radio host.\n")
    make_music(d / "bed.wav")
    (d / "cold-open.yaml").write_text(
        "music: bed.wav\nmusic_volume: 0.8\n" + extra + "segments:\n"
        "  - {type: music-only, duration: 0.3}\n"
        "  - {type: speech, duck_volume: 0.2, text: '{teaser}'}\n"
        "  - {type: speech, text: 'From {workspace}, I am {agent}.'}\n"
        "  - {type: fade-out, duration: 0.3}\n")
    return d


def add_plain_personality(config_dir: Path, name: str = "plain", front: str = "") -> Path:
    """A user personality that lists no voices."""
    d = config_dir / "personalities" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "personality.md").write_text(f"---\n{front}\n---\n\nSpeak plainly.\n" if front else "Speak plainly.\n")
    return d
