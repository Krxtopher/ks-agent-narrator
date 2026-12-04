from __future__ import annotations

import io

import pytest
from botocore.exceptions import ClientError, CredentialRetrievalError, NoCredentialsError, ProfileNotFound
from botocore.response import StreamingBody

from ks_agent_narrator.engines import get
from ks_agent_narrator.engines.base import EngineError, Voice
from ks_agent_narrator.engines.polly import engine as pe


def client_error(code: str, message: str = "nope") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "SynthesizeSpeech")


class FakeClient:
    def __init__(self, describe=None, synth=None):
        self.describe, self.synth, self.calls = describe, synth, []

    def describe_voices(self, **kw):
        self.calls.append(("describe", kw))
        if self.describe:
            raise self.describe
        return {"Voices": []}

    def synthesize_speech(self, **kw):
        self.calls.append(("synth", kw))
        if self.synth:
            raise self.synth
        return {"AudioStream": StreamingBody(io.BytesIO(b"ID3" + b"x" * 9000), 9003)}


@pytest.fixture
def fake(monkeypatch):
    holder = {"client": FakeClient()}
    monkeypatch.setattr(pe, "_client", lambda settings: holder["client"])
    return holder


def test_catalog_and_ids():
    e = get("polly")
    assert len(e.voices()) == 21 and e.default_voice == "ruth"
    assert e.voice_from_id("Gregory").id == "Gregory"
    assert e.voice_from_id("gregory") is None


def test_request_shapes():
    req = pe.build_request("Tom &amp; Jerry", Voice(id="Amy"), {"speed": "medium"})
    assert req["TextType"] == "ssml" and req["Text"] == "<speak>Tom &amp; Jerry</speak>"
    assert (req["Engine"], req["OutputFormat"], req["SampleRate"]) == ("generative", "mp3", "24000")
    req = pe.build_request("Hi.", Voice(id="Amy"), {"speed": "fast"})
    assert req["Text"] == '<speak><prosody rate="fast">Hi.</prosody></speak>'
    assert len(pe.build_request("x" * 5000, Voice(id="Amy"), {})["Text"]) == pe.TEXT_LIMIT + len("<speak></speak>")
    assert get("polly").tag_support({}).mode == "ssml"


def test_region(monkeypatch):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    assert pe.region({}) == "us-east-1"
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    assert pe.region({}) == "eu-west-1"
    assert pe.region({"region": "us-west-2"}) == "us-west-2"


@pytest.mark.parametrize("error, words", [
    (NoCredentialsError(), "No AWS credentials"),
    (ProfileNotFound(profile="work"), "doesn't exist"),
    (CredentialRetrievalError(provider="process", error_msg="boom"), "aws sso login"),
    (client_error("ExpiredTokenException"), "expired"),
    (client_error("AccessDeniedException"), "aren't allowed"),
    (client_error("ValidationException", "This voice does not support the selected engine"), "generative engine"),
    (client_error("ThrottlingException", "slow down"), "ThrottlingException: slow down"),
    (FileNotFoundError(2, "No such file or directory", "my-sso-helper"), "credential helper 'my-sso-helper' wasn't found"),
])
def test_errors_in_plain_words(error, words):
    assert words in str(pe._explain(error, {}))


def test_preflight(fake):
    e = get("polly")
    assert e.preflight({}, live=False) == []
    assert e.preflight({}, live=True) == [] and fake["client"].calls[0][0] == "describe"
    fake["client"] = FakeClient(describe=client_error("AccessDeniedException"))
    assert e.preflight({}, live=True) == []  # may speak without listing voices
    assert [c[0] for c in fake["client"].calls] == ["describe", "synth"]
    fake["client"] = FakeClient(describe=NoCredentialsError())
    (problem,) = e.preflight({}, live=True)
    assert "No AWS credentials" in problem.summary and "aws sts get-caller-identity" in problem.fix


def test_synthesize(fake):
    stream = get("polly").synthesize("Hello.", Voice(id="Ruth"), {"speed": "medium"})
    assert stream.format == "mp3" and b"".join(stream.chunks).startswith(b"ID3")
    fake["client"] = FakeClient(synth=client_error("UnrecognizedClientException"))
    with pytest.raises(EngineError, match="rejected the credentials"):
        get("polly").synthesize("Hello.", Voice(id="Ruth"), {})
