from __future__ import annotations

import pytest
from conftest import add_plain_personality

from ks_agent_narrator import engines, voices
from ks_agent_narrator.session import Session, voice_pool


def write_user(iso, engine: str, text: str):
    path = voices.user_file(engine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_catalog_adds_user_voices(iso):
    write_user(iso, "fake", """
anna:            # key taken by a built-in voice: renamed
  id: v-mine
  name: Anna Mine
  gender: female
dupe:            # id already built in: ignored
  id: v-bert
noid:
  name: Nobody
""")
    cat = voices.catalog(engines.get("fake"))
    keys = [v.key for v in cat]
    assert keys == ["anna", "bert", "cleo", "anna-user"]
    mine = cat[-1]
    assert mine.source == "user" and mine.id == "v-mine"
    assert "user-provided" in mine.describe()
    assert voices.resolve("Anna Mine", engines.get("fake")).id == "v-mine"


def test_broken_user_file_is_ignored(iso):
    write_user(iso, "fake", "anna: [unclosed")
    assert len(voices.catalog(engines.get("fake"))) == 3


def test_user_voices_join_every_pool(iso):
    write_user(iso, "fake", "zed:\n  id: v-zed\n  name: Zed\n")
    engine = engines.get("fake")
    pool = voice_pool("sassy-assistant", engine)  # voices: all
    assert [v.key for v in pool] == ["anna", "bert", "cleo", "zed"]
    # A personality that lists no voices: the engine's first voice (no default_voice), plus the user's
    add_plain_personality(iso / "config")
    assert [v.key for v in voice_pool("plain", engine)] == ["anna", "zed"]


def test_default_voice_for_real_engines(iso):
    add_plain_personality(iso / "config")
    assert [v.key for v in voice_pool("plain", engines.get("polly"))] == ["ruth"]
    assert [v.key for v in voice_pool("plain", engines.get("kokoro"))] == ["bm_daniel"]
    assert [v.key for v in voice_pool("plain", engines.get("elevenlabs"))] == ["ryan"]


def test_builtin_pools_per_engine(iso):
    assert [v.key for v in voice_pool("default", engines.get("elevenlabs"))] == ["ryan"]
    assert len(voice_pool("default", engines.get("polly"))) == 21
    tal = voice_pool("tal-parody", engines.get("kokoro"))
    assert [v.key for v in tal] == ["am_michael", "am_echo", "am_puck", "af_heart", "af_bella"]
    assert len(voice_pool("tal-parody", engines.get("elevenlabs"))) == 5
    assert len(voice_pool("sassy-assistant", engines.get("kokoro"))) == 26


def test_add_and_remove(iso):
    engine = engines.get("kokoro")
    v = voices.add_user_voice(engine, "am_adam")
    assert (v.key, v.name, v.gender, v.accent, v.source) == ("am_adam", "Adam", "male", "american", "user")
    with pytest.raises(ValueError, match="already in your voices"):
        voices.add_user_voice(engine, "am_adam")
    with pytest.raises(ValueError, match="already built in"):
        voices.add_user_voice(engine, "af_bella")
    with pytest.raises(ValueError, match="gender"):
        voices.add_user_voice(engine, "am_santa", gender="robot")
    v2 = voices.add_user_voice(engine, "am_santa", key="santa", notes="Ho ho ho")
    assert v2.key == "santa" and v2.notes == "Ho ho ho"
    assert voices.user_file("kokoro").read_text().startswith("# Your own voices")
    assert voices.remove_user_voice("kokoro", "Adam").key == "am_adam"
    assert [v.key for v in voices.user_voices("kokoro")] == ["santa"]
    with pytest.raises(ValueError):
        voices.remove_user_voice("kokoro", "adam")


def test_session_can_draw_and_pin_user_voices(iso):
    write_user(iso, "fake", "zed:\n  id: v-zed\n  name: Zed\n")
    (iso / "config" / "config.yaml").write_text("engine: fake\npersonality: sassy-assistant\nfake:\n  voice: zed\n")
    s = Session.create()
    assert s.voice.id == "v-zed" and s.voice.source == "user"


def test_gain_math():
    assert voices.gain_for(-27.0, -8.5, -21.4) == 5.6
    assert voices.gain_for(-30.0, -2.0, -21.4) == 1.0  # the peak ceiling limits the boost
    assert voices.gain_for(-5.0, -0.1, -21.4) == -12.0  # cuts are capped
    assert voices.median([3, 1, 2]) == 2 and voices.median([1, 2, 3, 4]) == 2.5


def test_write_measurements_keeps_layout(tmp_path):
    path = tmp_path / "v.yaml"
    path.write_text("# header\n\nanna:\n  id: a\n  gain_db: 9\n\nbert:\n  id: b\n")
    voices.write_measurements(path, {"anna": (-20.0, -3.0, -1.4), "bert": (-22.0, -4.0, 0.6)})
    text = path.read_text()
    assert text.startswith("# header")
    assert "  gain_db: 9" not in text
    assert "anna:\n  id: a\n  loudness: -20.0\n  peak: -3.0\n  gain_db: -1.4\n" in text
    assert text.rstrip().endswith("gain_db: 0.6")


def test_measure_uses_ffmpeg_and_writes_user_file(iso, monkeypatch):
    engine = engines.get("fakepcm")
    voices.add_user_voice(engine, "v-new", name="Newbie")
    new = voices.catalog(engine)[-1]
    monkeypatch.setattr(voices.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(voices, "measure_file", lambda path: (-18.0, -1.0))
    lines: list[str] = []
    failures = voices.measure(engine, {}, [new], target=-21.0, out=lines.append)
    assert failures == 0
    assert (voices.paths.cache_dir() / "loudness" / "fakepcm" / "default" / "v-new.audio").read_bytes()[:4] == b"RIFF"
    stored = voices.user_voices("fakepcm")[0]
    assert (stored.loudness, stored.peak, stored.gain_db) == (-18.0, -1.0, -3.0)
