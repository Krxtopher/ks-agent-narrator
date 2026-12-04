from __future__ import annotations

import json
import time

import numpy as np
import pytest
from conftest import add_cold_open_personality, wait_for

from ks_agent_narrator import audio, bus, cold_open, engines
from ks_agent_narrator.engines.base import PCM, AudioStream, Voice
from ks_agent_narrator.playback import Speaker


def log(iso):
    path = iso / "played.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_audio_helpers():
    pcm = audio.to_pcm(np.array([[0.5], [-0.5], [2.0]], dtype=np.float32))
    samples, rate = audio.decode(AudioStream(PCM, iter([pcm, b"\x01"]), sample_rate=16000, channels=1))
    assert rate == 16000 and samples.shape == (3, 1)
    assert samples[2, 0] == pytest.approx(1.0, abs=1e-3)  # clipped
    up = audio.resample(np.ones((100, 1), dtype=np.float32), 22050, 44100)
    assert len(up) == 200
    assert audio.channels(np.ones((5, 1), dtype=np.float32), 2).shape == (5, 2)
    assert audio.channels(np.ones((5, 2), dtype=np.float32), 1).shape == (5, 1)
    assert audio.apply_gain(np.full((2, 1), 0.5, dtype=np.float32), 6.0)[0, 0] == pytest.approx(0.998, abs=0.01)
    head = audio.wav_header(24000, 1)
    assert head[:4] == b"RIFF" and head[8:12] == b"WAVE" and len(head) == 44


def test_load_validates(tmp_path):
    (tmp_path / "cold-open.yaml").write_text("segments: []\n")
    with pytest.raises(cold_open.ColdOpenError, match="music"):
        cold_open.load(tmp_path / "cold-open.yaml")
    (tmp_path / "cold-open.yaml").write_text("music: ../../etc/passwd\nsegments: [{type: fade-out}]\n")
    with pytest.raises(cold_open.ColdOpenError, match="isn't beside"):
        cold_open.load(tmp_path / "cold-open.yaml")
    (tmp_path / "m.mp3").write_bytes(b"x")
    (tmp_path / "cold-open.yaml").write_text("music: m.mp3\nsegments: [{type: dance}]\n")
    with pytest.raises(cold_open.ColdOpenError, match="needs a type"):
        cold_open.load(tmp_path / "cold-open.yaml")


def test_fill_and_agent_names():
    assert cold_open.fill("From {workspace}, I'm {agent}. {other}", {"workspace": "src", "agent": "Kiro"}) == \
        "From src, I'm Kiro. {other}"
    assert cold_open.agent_name("claude-code") == "Claude Code"
    assert cold_open.agent_name("claude-ai") == "Claude"
    assert cold_open.agent_name("my_cool-agent") == "My Cool Agent"
    assert cold_open.agent_name(None) == "your assistant"


def test_mixer_ducks_and_fades():
    music = np.full((44100, 2), 0.5, dtype=np.float32)
    mix = cold_open.Mixer(music, 0.8, loop=True)
    level = lambda b: np.abs(np.frombuffer(b, dtype="<i2")).max() / 32767  # noqa: E731
    assert level(mix.block()) == pytest.approx(0.4, abs=0.01)
    mix.ramp(0.2, 0.1)
    blocks = list(mix.frames(0.2))
    assert level(blocks[-1]) == pytest.approx(0.1, abs=0.01)  # 0.5 * 0.2
    mix.ramp(0.0, 0.1)
    assert level(list(mix.frames(0.2))[-1]) == 0.0
    # Without looping, the music ends in silence.
    once = cold_open.Mixer(np.full((10, 2), 0.5, dtype=np.float32), 1.0, loop=False)
    assert level(once.block(20)) == pytest.approx(0.5, abs=0.01) and level(once.block(20)) == 0.0


def _job(iso, teaser="Today, a test.", engine_name="fakepcm"):
    d = add_cold_open_personality(iso / "config")
    spec = cold_open.load(d / "cold-open.yaml")
    engine = engines.get(engine_name)
    entry = bus.enqueue("s1", "the tester", engine_name, final=True)
    return cold_open.ColdOpen(entry, teaser, engine, Voice(id="v-anna", key="anna", gain_db=-2.0), {},
                              spec, {"teaser": teaser, "workspace": "repo", "agent": "Claude"})


def test_cold_open_plays_one_stereo_stream(iso):
    speaker = Speaker()
    speaker.submit(_job(iso))
    assert speaker.drain(30)
    assert speaker.failures() == []
    (played,) = log(iso)
    assert played["head"] == "RIFF"  # the custom test player gets a WAV header
    seconds = (played["bytes"] - 44) / (44100 * 2 * 2)
    # 0.3 music + 2 speech parts (3 and 5 words at 0.05 s) + breaths and ramps + 0.3 fade
    assert 1.5 < seconds < 3.5


def test_cold_open_reports_a_failed_part_but_still_plays(iso):
    speaker = Speaker()
    speaker.submit(_job(iso, teaser="please FAIL"))
    assert speaker.drain(30)
    (failure,) = speaker.failures()
    assert "skipped 1 spoken part" in failure and "fake engine refused" in failure
    assert len(log(iso)) == 1


def test_stop_ends_a_cold_open(iso, monkeypatch):
    monkeypatch.setenv("FAKE_PLAYER_DELAY", "5")
    speaker = Speaker()
    job = _job(iso)
    speaker.submit(job)
    wait_for(lambda: (bus.root() / "queue" / f"{job.entry_id}.json").exists()
             and json.loads((bus.root() / "queue" / f"{job.entry_id}.json").read_text()).get("player_pid"))
    started = time.monotonic()
    assert bus.stop_all() == 1
    assert speaker.drain(10)
    assert time.monotonic() - started < 4
    assert speaker.failures() == []
