"""ElevenLabs: streaming cloud TTS with freeform audio tags on v3 and v4 models."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterator

from ks_agent_narrator.engines.base import AudioStream, EngineError, Problem, TagSupport, Voice, load_voice_file

API_BASE = "https://api.elevenlabs.io/v1"
OUTPUT_FORMAT = "mp3_44100_64"
KEY_URL = "https://elevenlabs.io/app/settings/api-keys"
HERE = Path(__file__).resolve().parent

# Per-model features. Unknown models get conservative defaults.
MODEL_CAPS: dict[str, dict[str, Any]] = {
    "eleven_v4_turbo": {"tags": True, "style": False, "speed": False, "boost": False, "limit": 5000},
    "eleven_v4": {"tags": True, "style": False, "speed": False, "boost": False, "limit": 5000},
    "eleven_v3": {"tags": True, "style": False, "speed": True, "boost": False, "limit": 5000},
    "eleven_multilingual_v2": {"tags": False, "style": True, "speed": True, "boost": True, "limit": 10000},
    "eleven_flash_v2_5": {"tags": False, "style": True, "speed": True, "boost": True, "limit": 40000},
    "eleven_flash_v2": {"tags": False, "style": True, "speed": True, "boost": True, "limit": 30000},
}
_DEFAULT_CAPS = {"tags": False, "style": True, "speed": True, "boost": True, "limit": 5000}

SCHEMA: dict[str, dict[str, Any]] = {
    "voice": {"type": "string", "default": "random",
              "description": "random draws from the personality's voices each session; a voice key, name or ID pins one"},
    "model_id": {"type": "string", "default": "eleven_v4_turbo", "choices": list(MODEL_CAPS),
                 "description": "ElevenLabs model"},
    "stability": {"type": "number", "default": 0.5, "min": 0.0, "max": 1.0,
                  "description": "Lower is more expressive, higher more consistent"},
    "similarity_boost": {"type": "number", "default": 0.75, "min": 0.0, "max": 1.0,
                         "description": "How closely to match the original voice"},
    "style": {"type": "number", "default": 0.0, "min": 0.0, "max": 1.0,
              "description": "Style exaggeration; v2 models only"},
    "speed": {"type": "number", "default": 1.0, "min": 0.7, "max": 1.2,
              "description": "Speech speed; not supported by v4 models"},
}


def caps(model_id: str) -> dict[str, Any]:
    return MODEL_CAPS.get(model_id, _DEFAULT_CAPS)


def _api_key() -> str:
    from ks_agent_narrator import credentials

    return credentials.get("ELEVENLABS_API_KEY")


def _httpx():
    try:
        import httpx
    except ImportError:
        return None
    return httpx


def _error_detail(body: bytes) -> tuple[str, str]:
    """(status, message) from an ElevenLabs error body."""
    try:
        detail = json.loads(body.decode("utf-8", "replace")).get("detail")
    except (ValueError, AttributeError):
        return "", body.decode("utf-8", "replace")[:200]
    if isinstance(detail, dict):
        return str(detail.get("status") or detail.get("code") or ""), str(detail.get("message") or "")
    return "", str(detail)[:200]


def _explain(code: int, body: bytes) -> str:
    status, message = _error_detail(body)
    if status == "missing_permissions":
        return f"The ElevenLabs API key lacks Text to Speech access. Enable it for the key at {KEY_URL}."
    if status == "quota_exceeded":
        return "The ElevenLabs account is out of credits for this month."
    if status == "voice_not_found" or code == 404:
        return "ElevenLabs doesn't know this voice. Pick another with narrator_set_voice."
    if status == "invalid_api_key" or code == 401:
        return f"ElevenLabs rejected the API key. Create a new one at {KEY_URL} and update ELEVENLABS_API_KEY."
    return f"ElevenLabs returned HTTP {code}{': ' + message if message else ''}."


class ElevenLabsEngine:
    name = "elevenlabs"
    default_voice = "ryan"

    def settings_schema(self) -> dict[str, dict[str, Any]]:
        return SCHEMA

    def voices(self) -> list[Voice]:
        return load_voice_file(HERE / "voices.yaml")

    def voice_from_id(self, voice_id: str) -> Voice | None:
        """Any ElevenLabs voice id, even one not in the catalog."""
        for voice in self.voices():
            if voice.id == voice_id:
                return voice
        return Voice(id=voice_id) if re.fullmatch(r"[A-Za-z0-9]{20}", voice_id) else None

    def lookup_voice(self, voice_id: str) -> dict[str, Any]:
        """Name, gender, accent, age and notes for a voice, from ElevenLabs.
        {} when the key can't read voices or the call fails."""
        httpx = _httpx()
        if httpx is None or not _api_key():
            return {}
        try:
            r = httpx.get(f"{API_BASE}/voices/{voice_id}", headers={"xi-api-key": _api_key()}, timeout=20)
            if r.status_code != 200:
                return {}
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return {}
        labels = data.get("labels") or {}
        full = re.sub(r"\s+", " ", data.get("name") or "").strip()
        bits = re.split(r"\s+[-\u2013\u2014]\s*", full, maxsplit=1)
        name, rest = bits[0], (bits[1] if len(bits) > 1 else "")
        gender = (labels.get("gender") or "").lower()
        return {k: v for k, v in {
            "name": name or full or None,
            "gender": {"neutral": "non-binary"}.get(gender, gender) or None,
            "accent": (labels.get("accent") or "").lower() or None,
            "age": (labels.get("age") or "").replace("_", " ").lower() or None,
            "notes": rest or (data.get("description") or "").split(". ")[0][:110] or None,
        }.items() if v}

    def tag_support(self, settings: dict[str, Any]) -> TagSupport:
        if caps(settings.get("model_id", "")).get("tags"):
            return TagSupport("passthrough", "freeform [tags] are performance directions")
        return TagSupport("strip", f"{settings.get('model_id')} doesn't support audio tags")

    def steering(self, settings: dict[str, Any]) -> str:
        if self.tag_support(settings).mode != "passthrough":
            return ("The current ElevenLabs model doesn't support audio tags. Don't put words in "
                    "square brackets in your lines.")
        return (HERE / "steering.md").read_text(encoding="utf-8")

    def preflight(self, settings: dict[str, Any], *, live: bool) -> list[Problem]:
        httpx = _httpx()
        if httpx is None:
            return [Problem("The ElevenLabs engine isn't installed.",
                            "Install ks-agent-narrator with the elevenlabs extra, e.g. "
                            "`uvx --from 'ks-agent-narrator[elevenlabs] @ git+...' ks-agent-narrator mcp`.")]
        if not _api_key():
            return [Problem(
                "No ElevenLabs API key was found.",
                f"Create a key at {KEY_URL} (it needs Text to Speech access), then run "
                "`ks-agent-narrate setup --engines elevenlabs` in a terminal: it asks for the key with hidden "
                "input and stores it in the Keychain. (ELEVENLABS_API_KEY in the environment also "
                "works.) Never paste the key into the chat.")]
        if not live:
            return []
        try:
            r = httpx.get(f"{API_BASE}/models", headers={"xi-api-key": _api_key()}, timeout=8.0)
        except httpx.HTTPError as e:
            return [Problem(f"Couldn't reach ElevenLabs ({type(e).__name__}).",
                            "Check the network connection, then try again.")]
        if r.status_code == 200:
            return []
        status, _ = _error_detail(r.content)
        if status == "missing_permissions":
            return []  # a key scoped to TTS only may not list models; that's fine
        return [Problem(_explain(r.status_code, r.content))]

    def synthesize(self, text: str, voice: Voice, settings: dict[str, Any]) -> AudioStream:
        httpx = _httpx()
        if httpx is None:
            raise EngineError("The ElevenLabs engine isn't installed (missing the elevenlabs extra).")
        key = _api_key()
        if not key:
            raise EngineError("No ElevenLabs API key was found. Run `ks-agent-narrate setup` to store one.")
        model = settings.get("model_id") or SCHEMA["model_id"]["default"]
        c = caps(model)
        vs: dict[str, Any] = {"stability": settings.get("stability"), "similarity_boost": settings.get("similarity_boost")}
        if c["speed"]:
            vs["speed"] = settings.get("speed")
        if c["style"]:
            vs["style"] = settings.get("style")
        if c["boost"]:
            vs["use_speaker_boost"] = True
        body = {"text": text[: c["limit"]], "model_id": model,
                "voice_settings": {k: v for k, v in vs.items() if v is not None}}

        client = httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0))
        try:
            request = client.build_request(
                "POST", f"{API_BASE}/text-to-speech/{voice.id}/stream",
                params={"output_format": OUTPUT_FORMAT},
                headers={"xi-api-key": key, "Content-Type": "application/json"}, json=body)
            response = client.send(request, stream=True)
        except httpx.HTTPError as e:
            client.close()
            raise EngineError(f"Couldn't reach ElevenLabs ({type(e).__name__}).") from None
        if response.status_code != 200:
            content = response.read()
            response.close()
            client.close()
            raise EngineError(_explain(response.status_code, content))

        def chunks() -> Iterator[bytes]:
            try:
                yield from response.iter_bytes(chunk_size=4096)
            except httpx.HTTPError as e:
                raise EngineError(f"The ElevenLabs stream broke off ({type(e).__name__}).") from None
            finally:
                response.close()
                client.close()

        return AudioStream(format="mp3", chunks=chunks(), sample_rate=44100)
