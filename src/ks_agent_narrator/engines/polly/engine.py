"""Amazon Polly: streaming cloud TTS with the generative engine, using the
user's own AWS credentials (profile, SSO, or a credential_process helper)."""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Iterator

from ks_agent_narrator.engines.base import AudioStream, EngineError, Problem, TagSupport, Voice, load_voice_file

HERE = Path(__file__).resolve().parent
POLLY_ENGINE = "generative"
SAMPLE_RATE = 24000
TEXT_LIMIT = 3000  # SynthesizeSpeech's limit on billed characters
FALLBACK_REGION = "us-east-1"
SPEEDS = ["x-slow", "slow", "medium", "fast", "x-fast"]
_VOICE_ID = re.compile(r"^[A-Z][a-zA-Z]+$")

SCHEMA: dict[str, dict[str, Any]] = {
    "voice": {"type": "string", "default": "random",
              "description": "random draws from the personality's voices each session; a voice key, name or Polly voice ID pins one"},
    "region": {"type": "string", "default": None,
               "description": "AWS region with Polly's generative engine (default: AWS_REGION, else us-east-1)"},
    "profile": {"type": "string", "default": None,
                "description": "AWS profile (default: AWS_PROFILE, else the default credential chain)"},
    "speed": {"type": "string", "default": "medium", "choices": SPEEDS, "description": "Speaking rate"},
    "endpoint_url": {"type": "string", "default": None, "description": "Custom Polly endpoint (rarely needed)"},
}

CREDENTIAL_FIX = (
    "Make sure AWS credentials work in a terminal (`aws sts get-caller-identity`). If you use a named "
    "profile, set `profile:` under `polly:` in ~/.config/ks-agent-narrator/config.yaml, or AWS_PROFILE in this "
    "MCP server's \"env\" block, and restart the app.")


def _boto():
    try:
        import boto3
        import botocore.exceptions as exc
        from botocore.config import Config
    except ImportError:
        return None
    return boto3, exc, Config


def region(settings: dict[str, Any]) -> str:
    return (settings.get("region") or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION") or FALLBACK_REGION)


_clients: dict[tuple, Any] = {}
_clients_lock = threading.Lock()


def _client(settings: dict[str, Any]):
    """A Polly client, kept per (profile, region, endpoint) so later lines
    skip the credential and connection setup."""
    boto3, _, Config = _boto()
    key = (settings.get("profile") or None, region(settings), settings.get("endpoint_url") or None)
    with _clients_lock:
        client = _clients.get(key)
        if client is None:
            session = boto3.Session(profile_name=key[0]) if key[0] else boto3.Session()
            client = session.client("polly", region_name=key[1], endpoint_url=key[2],
                                    config=Config(retries={"max_attempts": 2, "mode": "adaptive"},
                                                  connect_timeout=5, read_timeout=30))
            _clients[key] = client
        return client


def _explain(e: Exception, settings: dict[str, Any]) -> Problem:
    """A plain-words problem for any boto error. Never includes secrets."""
    _, exc, _ = _boto()
    where = region(settings)
    if isinstance(e, exc.ProfileNotFound):
        return Problem(f"The AWS profile {settings.get('profile') or os.environ.get('AWS_PROFILE')!r} doesn't exist.",
                       "Check the profile name in ~/.aws/config. " + CREDENTIAL_FIX)
    if isinstance(e, exc.NoCredentialsError):
        return Problem("No AWS credentials were found for Polly.", CREDENTIAL_FIX)
    if isinstance(e, exc.CredentialRetrievalError):
        return Problem("Fetching AWS credentials failed (the profile's credential_process or SSO login).",
                       "Run the profile's login in a terminal, e.g. `aws sso login`, then try again. " + CREDENTIAL_FIX)
    if isinstance(e, (exc.EndpointConnectionError, exc.ConnectTimeoutError, exc.ReadTimeoutError)):
        return Problem(f"Couldn't reach Polly in {where} ({type(e).__name__}).",
                       "Check the network connection, and that the region offers Polly.")
    if isinstance(e, exc.ClientError):
        err = e.response.get("Error", {})
        code, message = str(err.get("Code", "")), str(err.get("Message", ""))[:200]
        if code in ("UnrecognizedClientException", "InvalidSignatureException", "ExpiredToken",
                    "ExpiredTokenException", "InvalidClientTokenId", "SignatureDoesNotMatch"):
            return Problem(f"AWS rejected the credentials ({code}); they may have expired.", CREDENTIAL_FIX)
        if code in ("AccessDeniedException", "AccessDenied"):
            return Problem("These AWS credentials aren't allowed to use Polly (polly:SynthesizeSpeech).",
                           "Use a profile whose role allows Polly. " + CREDENTIAL_FIX)
        if code == "ValidationException" and "engine" in message.lower():
            return Problem(f"Polly's generative engine isn't available for this voice or in {where}.",
                           "Set `region:` under `polly:` in config.yaml to one that has it, such as us-east-1.")
        if code == "TextLengthExceededException":
            return Problem("The line is too long for Polly. Keep lines to a few sentences.")
        return Problem(f"Polly returned {code or 'an error'}{': ' + message if message else ''}.")
    if isinstance(e, exc.BotoCoreError):
        return Problem(f"The AWS SDK failed: {e}")
    if isinstance(e, FileNotFoundError):  # a credential_process helper that isn't on PATH
        helper = e.filename or "a helper"
        return Problem(f"The AWS profile's credential helper {helper!r} wasn't found on PATH.",
                       f"Find its folder with `which {helper}` in a terminal, and make sure your shell profile "
                       "adds it to PATH (or set PATH in this MCP server's \"env\" block). Then restart the app.")
    return Problem(f"{type(e).__name__}: {e}")


def build_request(ssml: str, voice: Voice, settings: dict[str, Any]) -> dict[str, Any]:
    """ssml is an escaped SSML body from tags.prepare(); the speed setting
    wraps the whole line."""
    speed = settings.get("speed") or "medium"
    body = ssml[:TEXT_LIMIT]
    if speed != "medium" and speed in SPEEDS:
        body = f'<prosody rate="{speed}">{body}</prosody>'
    return {"Engine": POLLY_ENGINE, "OutputFormat": "mp3", "SampleRate": str(SAMPLE_RATE),
            "Text": f"<speak>{body}</speak>", "TextType": "ssml", "VoiceId": voice.id}


class PollyEngine:
    name = "polly"
    default_voice = "ruth"

    def settings_schema(self) -> dict[str, dict[str, Any]]:
        return SCHEMA

    def voices(self) -> list[Voice]:
        return load_voice_file(HERE / "voices.yaml")

    def voice_from_id(self, voice_id: str) -> Voice | None:
        for voice in self.voices():
            if voice.id == voice_id:
                return voice
        return Voice(id=voice_id) if _VOICE_ID.match(voice_id) else None

    def tag_support(self, settings: dict[str, Any]) -> TagSupport:
        return TagSupport("ssml", "pauses and a few delivery tags become SSML; the rest are dropped")

    def steering(self, settings: dict[str, Any]) -> str:
        return (HERE / "steering.md").read_text(encoding="utf-8")

    def preflight(self, settings: dict[str, Any], *, live: bool) -> list[Problem]:
        boto = _boto()
        if boto is None:
            return [Problem("The Polly engine isn't installed.",
                            "Install ks-agent-narrator with the polly extra, e.g. "
                            "`uvx --from 'ks-agent-narrator[polly] @ git+...' ks-agent-narrator mcp`.")]
        if not live:
            return []
        _, exc, _ = boto
        try:
            client = _client(settings)
            try:
                client.describe_voices(Engine=POLLY_ENGINE, LanguageCode="en-US")
            except exc.ClientError as e:
                if e.response.get("Error", {}).get("Code") not in ("AccessDeniedException", "AccessDenied"):
                    raise
                # A role may allow speech but not listing voices: try a tiny real request.
                client.synthesize_speech(**build_request("Hi.", Voice(id="Ruth"), settings))["AudioStream"].close()
        except Exception as e:  # every boto error becomes a plain problem
            return [_explain(e, settings)]
        return []

    def synthesize(self, text: str, voice: Voice, settings: dict[str, Any]) -> AudioStream:
        if _boto() is None:
            raise EngineError("The Polly engine isn't installed (missing the polly extra).")
        try:
            response = _client(settings).synthesize_speech(**build_request(text, voice, settings))
        except Exception as e:
            raise EngineError(str(_explain(e, settings))) from None
        body = response["AudioStream"]

        def chunks() -> Iterator[bytes]:
            try:
                yield from body.iter_chunks(chunk_size=4096)
            except Exception as e:
                raise EngineError(f"The Polly stream broke off ({type(e).__name__}).") from None
            finally:
                body.close()

        return AudioStream(format="mp3", chunks=chunks(), sample_rate=SAMPLE_RATE)
