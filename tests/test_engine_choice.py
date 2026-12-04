"""The default engine, and the spoken offer to choose another."""

from __future__ import annotations

import subprocess
import sys

import pytest
from conftest import add_cold_open_personality, isolated_env, played, wait_for

from ks_agent_narrator import config, engine_choice
from ks_agent_narrator.mcp_server import Narrator

OFFER = "Would you like a different engine?"


@pytest.fixture
def unset(iso, monkeypatch):
    """No engine anywhere, with the fake engine standing in for Kokoro."""
    (iso / "config" / "config.yaml").write_text("personality: sassy-assistant\n")
    monkeypatch.setattr(config, "DEFAULT_ENGINE", "fake")
    return iso


def test_default_engine_is_kokoro():
    assert config.DEFAULT_ENGINE == "kokoro"
    line = engine_choice.spoken_line("kokoro")
    assert "Kokoro" in line and "locally" in line and line.endswith(OFFER)
    assert "locally" not in engine_choice.spoken_line("polly")
    assert len(line) < 130  # short enough to say; the list of engines stays in text


def test_falls_back_when_kokoro_isnt_installed(monkeypatch):
    monkeypatch.setattr(engine_choice, "installed", lambda name: name == "elevenlabs")
    assert engine_choice.default_engine() == "elevenlabs"


def test_unchosen_engine_is_announced_once(unset):
    n = Narrator()
    text = n.start(None, None, None)
    assert "## Engine choice" in text and "in text only" in text
    for name in ("kokoro", "polly", "elevenlabs"):
        assert f"- {name}" in text
    assert "greeting: already spoken" in text
    wait_for(lambda: played(unset))
    assert played(unset)[0].endswith(f"I'm narrating with fake. {OFFER}")
    again = n.start(None, None, None)
    assert "## Engine choice" not in again
    n.stop()


def test_offer_joins_the_greeting(unset):
    n = Narrator()
    n.start(None, None, "Hello there.")
    wait_for(lambda: played(unset))
    assert played(unset) == [played(unset)[0]] and played(unset)[0].endswith(f"|Hello there. I'm narrating with fake. {OFFER}")
    n.stop()


def test_chosen_engine_sticks_and_isnt_announced(unset):
    n = Narrator()
    assert "## Engine choice" not in n.start("fakepcm", None, None)
    text = n.start(None, None, None)
    assert "engine: fakepcm" in text and "## Engine choice" not in text
    n.stop()


def test_configured_engine_isnt_announced(iso):
    assert "## Engine choice" not in Narrator().start(None, None, None)  # config.yaml says engine: fake


def test_with_a_cold_open_the_model_says_it_after(unset):
    add_cold_open_personality(unset / "config")
    text = Narrator().start(None, None, None, personality="radio")
    assert "Right after the cold open" in text and OFFER in text
    assert played(unset) == []


def test_setup_doesnt_pin_the_default(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), **isolated_env(tmp_path)}  # config.yaml has engine: fake
    subprocess.run(["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()), sys.executable, "-m", "ks_agent_narrator",
                    "setup", "--yes", "--command", f"{sys.executable} -m ks_agent_narrator", "--engines", "kokoro",
                    "--clients", "none", "--no-speak"], capture_output=True, text=True, timeout=120)
    assert "engine:" not in (tmp_path / "config" / "config.yaml").read_text()
