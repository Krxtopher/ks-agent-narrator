"""The interface every TTS engine implements.

An engine only turns text into audio and describes itself. Playback, the
speech queue, loudness gain, session state and the model's instructions live
in the core, so every engine gets them for free.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, ClassVar, Iterator, Protocol, runtime_checkable


@dataclass(frozen=True)
class Voice:
    id: str  # the engine's own voice id
    key: str | None = None  # short catalog name; None for a raw id
    name: str | None = None
    gender: str | None = None  # male | female | non-binary
    accent: str | None = None  # lowercase, e.g. "british (london)"
    notes: str | None = None
    gain_db: float = 0.0  # playback gain that evens out loudness across voices
    source: str = "builtin"  # "builtin" or "user"
    age: str | None = None
    language: str | None = None  # the provider's language code, e.g. "en-GB"
    loudness: float | None = None  # measured LUFS (ks-agent-narrate voices measure)
    peak: float | None = None  # measured true peak, dBTP

    @property
    def label(self) -> str:
        return self.name or self.key or self.id

    def describe(self) -> str:
        extra = ", ".join(p for p in (self.gender, self.accent, "user-provided" if self.source == "user" else None) if p)
        return f"{self.label} ({extra})" if extra else self.label


@dataclass(frozen=True)
class Problem:
    """Something that stops the narrator speaking, in plain words."""

    summary: str
    fix: str = ""
    retry: bool = False  # temporary (e.g. a download in progress): try again shortly

    def __str__(self) -> str:
        return f"{self.summary}\n{self.fix}".strip()


PCM = "pcm_s16le"  # raw signed 16-bit little-endian samples, interleaved


@dataclass
class AudioStream:
    """Audio as it arrives. format is "mp3" or PCM ("pcm_s16le"); raw PCM
    must give its sample_rate and channels."""

    format: str
    chunks: Iterator[bytes]
    sample_rate: int | None = None
    channels: int = 1


@dataclass(frozen=True)
class TagSupport:
    """How the engine wants [audio tags]: "passthrough" (kept as directions),
    "strip" (removed; pauses become punctuation) or "ssml" (an escaped SSML
    body, see tags.py). synthesize() always gets text prepared this way."""

    mode: str
    note: str = ""


class EngineError(Exception):
    """Synthesis failed. The message is shown to the model, so it says what
    went wrong and how to fix it, and never contains secrets."""


@runtime_checkable
class Engine(Protocol):
    """Optional extras an engine may also define (found with hasattr):

    - default_voice: ClassVar[str], the voice key used when a personality
      names none.
    - voice_from_id(id) -> Voice | None: accept a raw voice id that isn't in
      the catalog.
    - lookup_voice(id) -> dict: name, gender, accent, age and notes for one
      of the user's voices, from the provider ({} if unknown).
    """

    name: ClassVar[str]

    def preflight(self, settings: dict[str, Any], *, live: bool) -> list[Problem]:
        """Dependencies and credentials. With live=True, make a real, free
        request so a bad key fails here rather than in the background."""
        ...

    def voices(self) -> list[Voice]:
        """The built-in catalog. The core adds the user's own voices."""
        ...

    def synthesize(self, text: str, voice: Voice, settings: dict[str, Any]) -> AudioStream:
        """Start synthesis. Errors that can be detected before audio flows
        (bad key, unknown voice, quota) raise EngineError here."""
        ...

    def tag_support(self, settings: dict[str, Any]) -> TagSupport: ...

    def steering(self, settings: dict[str, Any]) -> str:
        """Engine-specific guidance for the model (Markdown), or ""."""
        ...

    def settings_schema(self) -> dict[str, dict[str, Any]]:
        """{key: {"type", "default", "description", optional "min"/"max"/"choices"}}."""
        ...


# ─── Helpers shared by engines ──────────────────────────────────────────────


def find_voice(query: str, voices: list[Voice]) -> Voice | None:
    """A voice by key, id, full name or first name (case-insensitive)."""
    q = query.strip().casefold()
    if not q:
        return None
    for test in (
        lambda v: (v.key or "").casefold() == q,
        lambda v: v.id.casefold() == q,
        lambda v: (v.name or "").casefold() == q,
        lambda v: bool(v.name) and v.name.split()[0].casefold() == q,
    ):
        matches = [v for v in voices if test(v)]
        if len(matches) == 1:
            return matches[0]
    return None



def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=16)
def _read_voice_file(path: str, mtime: float, source: str) -> tuple[Voice, ...]:
    import yaml

    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return ()
    voices = []
    for key, entry in raw.items():
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        key = str(key).lower()
        voices.append(Voice(
            id=str(entry["id"]), key=key, name=entry.get("name") or key.capitalize(),
            gender=entry.get("gender"), accent=entry.get("accent"), notes=entry.get("notes"),
            gain_db=_number(entry.get("gain_db")) or 0.0, source=source, age=entry.get("age"),
            language=entry.get("language"), loudness=_number(entry.get("loudness")),
            peak=_number(entry.get("peak")),
        ))
    return tuple(voices)


def load_voice_file(path: Path, source: str = "builtin") -> list[Voice]:
    """Voices from a voices.yaml-style file ({key: {id, name, gender, ...}}).
    A missing file has no voices; a broken one raises yaml.YAMLError."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    return list(_read_voice_file(str(path), mtime, source))
