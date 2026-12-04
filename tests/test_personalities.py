from __future__ import annotations

import re

import pytest
from conftest import add_plain_personality

from ks_agent_narrator import engines, personalities
from ks_agent_narrator.engines.base import TagSupport
from ks_agent_narrator.session import Session, SessionError
from ks_agent_narrator.steering import compose
from ks_agent_narrator.tags import prepare, strip, tags_in, to_ssml

V1 = ("default", "sassy-assistant", "tal-parody")
REAL = ("kokoro", "polly", "elevenlabs")


# ─── Tags ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("line, kokoro, polly", [
    ("[sighs] Fine. [pause] Doing it now.", "Fine... Doing it now.", 'Fine. <break time="500ms"/> Doing it now.'),
    ("Three failing. [long pause] Not ideal.", "Three failing... Not ideal.",
     'Three failing. <break time="1000ms"/> Not ideal.'),
    ("[pause] Hello. [pause]", "Hello.", "Hello."),
    ("Tom & Jerry <3 [laughs]", "Tom & Jerry <3", "Tom &amp; Jerry &lt;3"),
    ("So. [softly] It was there all along. And then nothing.", "So. It was there all along. And then nothing.",
     'So. <prosody volume="soft">It was there all along.</prosody> And then nothing.'),
    ("[whispers] Between us. [rushed] Let's go! Done", "Between us. Let's go! Done",
     '<prosody volume="x-soft">Between us.</prosody> <prosody rate="fast">Let\'s go!</prosody> Done'),
    ("Well, [drawn out] okay.", "Well, okay.", "Well, okay."),  # mid-sentence: Polly needs whole sentences
    ("[softly] Trailing off", "Trailing off", '<prosody volume="soft">Trailing off</prosody>'),
    ("[Laughs Softly]  Okay  , fine.", "Okay, fine.", "Okay, fine."),
])
def test_tags_per_engine(line, kokoro, polly):
    assert strip(line) == kokoro
    assert to_ssml(line) == polly
    assert prepare(line, TagSupport("passthrough")) == line.strip()


def test_no_tag_survives_on_kokoro_or_polly():
    palette = ["[dryly]", "[sighs]", "[pause]", "[in disbelief]", "[clears throat]", "[wistful]", "[softly]"]
    line = " ".join(f"{t} Word {i}." for i, t in enumerate(palette))
    for support in (TagSupport("strip"), TagSupport("ssml")):
        out = prepare(line, support)
        assert tags_in(out) == [] and "[" not in out, out
    assert len(tags_in(line)) == len(palette)


# ─── Personalities ──────────────────────────────────────────────────────────


def test_v1_personalities_ship(iso):
    assert set(V1) <= set(personalities.names())
    for name in V1:
        p = personalities.find(name)
        assert p.source == "builtin" and p.description and p.engines is None
        assert all(p.supports(e) for e in REAL)
    assert personalities.find("tal-parody").cold_open_file() is not None
    assert personalities.find("../etc") is None


def test_neutral_text_has_no_tags_or_markup(iso):
    """Tags and markup belong in engine overlays, never the shared character."""
    for name in V1:
        body = (personalities.find(name).path / "personality.md").read_text()
        assert not re.search(r"\[[A-Za-z]", body), name
        assert "<" not in body, name  # Quick rejects HTML-looking text


def test_overlays_apply_per_engine(iso):
    sassy = personalities.find("sassy-assistant")
    assert "[dryly]" in sassy.text("elevenlabs")
    assert "[dryly]" not in sassy.text("polly") and "Polly" in sassy.text("polly")
    assert "Kokoro" in personalities.find("tal-parody").text("kokoro")
    assert personalities.find("default").text("kokoro") == personalities.find("default").text("polly")


def test_user_personalities_override_and_limit_engines(iso):
    d = add_plain_personality(iso / "config", "sassy-assistant", front="description: Mine\nengines: [fake]")
    p = personalities.find("sassy-assistant")
    assert p.source == "user" and p.description == "Mine" and p.engines == ["fake"]
    assert personalities.names().count("sassy-assistant") == 1
    (iso / "config" / "config.yaml").write_text("engine: fake\npersonality: sassy-assistant\n")
    assert Session.create().personality == "sassy-assistant"
    with pytest.raises(SessionError, match="only works with fake"):
        Session.create("kokoro")
    (d / "engines").mkdir()
    (d / "engines" / "fake.md").write_text("Fake overlay.")
    assert p.text("fake") == "Speak plainly.\n\nFake overlay."


def test_personality_chosen_per_session(iso):
    assert Session.create(personality="tal-parody").personality == "tal-parody"
    with pytest.raises(SessionError, match="Unknown personality"):
        Session.create(personality="nope")


# ─── Composed steering on every engine ──────────────────────────────────────


@pytest.mark.parametrize("engine", REAL)
@pytest.mark.parametrize("name", V1)
def test_steering_for_every_personality_and_engine(iso, engine, name):
    settings_cfg = "elevenlabs:\n  model_id: eleven_v4_turbo\n"
    (iso / "config" / "config.yaml").write_text(f"engine: {engine}\npersonality: {name}\n{settings_cfg}")
    s = Session.create()
    text = compose(s)
    assert f"personality: {name} (" in text and "BEGIN NARRATOR VOICE" in text
    assert ("\ncold_open: available\n" in text) == (name == "tal-parody")
    for banned in ("speak.py", ".venv", "--final", "SKILL.md", "<break", "<prosody", "<speak"):
        assert banned not in text, banned
    assert not re.search(r"<[a-z/]", text), "no HTML-looking text"
    tags = re.findall(r"\[[a-z][a-z ,'-]*\]", text)
    if engine == "elevenlabs":
        assert tags or name == "default"
    else:
        assert tags == [], tags  # Kokoro and Polly get no mention of tags


def test_elevenlabs_v2_gets_no_tag_guide(iso):
    (iso / "config" / "config.yaml").write_text(
        "engine: elevenlabs\npersonality: sassy-assistant\nelevenlabs:\n  model_id: eleven_multilingual_v2\n")
    s = Session.create()
    assert s.engine.tag_support(s.settings).mode == "strip"
    assert "doesn't support audio tags" in compose(s)


def test_all_engines_registered():
    assert set(REAL) <= set(engines.names())
