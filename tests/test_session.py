import pytest

from ks_agent_narrator import bus
from ks_agent_narrator.session import Session, SessionError, voice_pool
from ks_agent_narrator.steering import compose


def test_draw_avoids_voices_in_use_and_the_last_draw(iso):
    taken = Session.create()
    for _ in range(10):
        other = Session.create()
        assert other.voice.id != taken.voice.id
        bus._remove(bus._session_file(other.id))  # keep only `taken` active


def test_pinned_voice_and_first_name_lookup(iso):
    (iso / "config" / "config.yaml").write_text("engine: fake\npersonality: default\nfake:\n  voice: bert\n")
    s = Session.create()
    assert s.voice.key == "bert" and s.voice_how == "pinned in config.yaml"
    assert s.set_voice("Cleo").key == "cleo"
    assert s.set_voice("bert").name == "Bert Lee"
    with pytest.raises(SessionError):
        s.set_voice("nobody")


def test_session_id_reuse_keeps_voice_and_name(iso):
    s = Session.create(name="the docs agent.")
    assert s.name == "the docs agent"
    again = Session.create(session_id=s.id)
    assert again.voice.id == s.voice.id and again.name == "the docs agent"


def test_unknown_engine_and_personality(iso):
    with pytest.raises(SessionError, match="Unknown engine"):
        Session.create("nope")
    (iso / "config" / "config.yaml").write_text("engine: fake\npersonality: nope\n")
    with pytest.raises(SessionError, match="Unknown personality"):
        Session.create()


def test_a_personality_without_voices_falls_back_to_one_voice(iso):
    from conftest import add_plain_personality

    add_plain_personality(iso / "config")
    (iso / "config" / "config.yaml").write_text("engine: fake\npersonality: plain\n")
    s = Session.create()
    assert len(voice_pool("plain", s.engine)) == 1


def test_steering_has_no_shell_mechanics(iso):
    text = compose(Session.create(name="the test agent"))
    assert "your_name: the test agent" in text
    assert "BEGIN NARRATOR VOICE" in text and "Fake steering." in text
    for banned in ("speak.py", ".venv", "--final", "<script", "SKILL.md"):
        assert banned not in text
