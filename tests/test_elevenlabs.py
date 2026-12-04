import json
import os

import httpx
import pytest

from ks_agent_narrator.engines import get
from ks_agent_narrator.engines.base import EngineError, Voice
from ks_agent_narrator.engines.elevenlabs import engine as el

V4 = {"model_id": "eleven_v4_turbo", "stability": 0.5, "similarity_boost": 0.75, "style": 0.0, "speed": 0.95}
V2 = {**V4, "model_id": "eleven_multilingual_v2"}


@pytest.fixture
def mock_api(iso, monkeypatch):
    """Route the engine's httpx calls to a handler; returns the captured requests."""
    seen = []
    state = {"handler": lambda r: httpx.Response(200, content=b"ID3audio")}
    transport = httpx.MockTransport(lambda r: (seen.append(r), state["handler"](r))[1])
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=transport, **kw))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: real_client(transport=transport).get(url, **kw))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk-test-not-real")
    return seen, state


def test_registered_and_catalog_loads():
    engine = get("elevenlabs")
    voices = engine.voices()
    assert len(voices) > 50
    bella = next(v for v in voices if v.key == "bella")
    assert bella.gender == "female" and bella.accent == "american" and bella.gain_db != 0
    assert engine.voice_from_id("abcdefghij0123456789").id == "abcdefghij0123456789"
    assert engine.voice_from_id("not-an-id") is None


def test_tags_and_steering_follow_the_model():
    engine = get("elevenlabs")
    assert engine.tag_support(V4).mode == "passthrough"
    assert engine.tag_support(V2).mode == "strip"
    assert "[sighs]" in engine.steering(V4)
    assert "doesn't support audio tags" in engine.steering(V2)


def test_payload_respects_model_caps(mock_api):
    seen, _ = mock_api
    engine = get("elevenlabs")
    stream = engine.synthesize("[sighs] Hello.", Voice(id="abcdefghij0123456789"), V4)
    assert b"".join(stream.chunks) == b"ID3audio"
    body = json.loads(seen[-1].content)
    assert seen[-1].url.path == "/v1/text-to-speech/abcdefghij0123456789/stream"
    assert seen[-1].headers["xi-api-key"] == "sk-test-not-real"
    assert body["model_id"] == "eleven_v4_turbo" and body["text"] == "[sighs] Hello."
    assert "speed" not in body["voice_settings"] and "style" not in body["voice_settings"]
    engine.synthesize("Hi", Voice(id="abcdefghij0123456789"), V2)
    assert {"speed", "style", "use_speaker_boost"} <= set(json.loads(seen[-1].content)["voice_settings"])


@pytest.mark.parametrize("code,status,expect", [
    (401, "invalid_api_key", "rejected the API key"),
    (401, "missing_permissions", "lacks Text to Speech access"),
    (401, "quota_exceeded", "out of credits"),
    (404, "voice_not_found", "doesn't know this voice"),
    (500, "", "HTTP 500"),
])
def test_errors_are_explained(mock_api, code, status, expect):
    _, state = mock_api
    state["handler"] = lambda r: httpx.Response(code, json={"detail": {"status": status, "message": "x"}})
    with pytest.raises(EngineError, match=expect) as e:
        get("elevenlabs").synthesize("Hi", Voice(id="abcdefghij0123456789"), V4)
    assert "sk-test" not in str(e.value)


def test_preflight(mock_api, monkeypatch):
    _, state = mock_api
    engine = get("elevenlabs")
    assert engine.preflight(V4, live=True) == []
    state["handler"] = lambda r: httpx.Response(401, json={"detail": {"status": "missing_permissions"}})
    assert engine.preflight(V4, live=True) == []
    state["handler"] = lambda r: httpx.Response(401, json={"detail": {"status": "invalid_api_key"}})
    assert "rejected" in str(engine.preflight(V4, live=True)[0])
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    problem = engine.preflight(V4, live=True)[0]
    assert "No ElevenLabs API key" in problem.summary and "Never paste" in problem.fix and "setup" in problem.fix


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("KS_AGENT_NARRATOR_LIVE"), reason="set KS_AGENT_NARRATOR_LIVE=1 to hit the real API")
def test_live_synthesis():
    engine = get("elevenlabs")
    assert engine.preflight(V4, live=True) == []
    audio = b"".join(engine.synthesize("Live test.", engine.voices()[0], V4).chunks)
    assert len(audio) > 1000
