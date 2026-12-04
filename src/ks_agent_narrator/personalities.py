"""Personalities: an engine-neutral character, optional per-engine overlays,
per-engine voice pools, and an optional cold open.

    personalities/<name>/
    ├── personality.md        # front matter (description, engines), then the character
    ├── engines/<engine>.md   # optional: what this character needs on one engine
    ├── voices.yaml           # optional: {elevenlabs: all, polly: [amy, brian], default: all}
    ├── cold-open.yaml        # optional
    └── cold-open-music.mp3   # optional

User personalities in ~/.config/ks-agent-narrator/personalities/ override built-in
ones of the same name, as whole folders. Everything is read fresh on each
call, so edits apply at the next narrator_start.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ks_agent_narrator import paths

_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)


def _bases() -> list[tuple[Path, str]]:
    return [(paths.config_dir() / "personalities", "user"), (paths.data_dir() / "personalities", "builtin")]


def read_frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    match = _FRONT.match(text)
    if not match:
        return {}
    try:
        data = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _body(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return _FRONT.sub("", text, count=1).strip()


@dataclass(frozen=True)
class Personality:
    name: str
    path: Path
    source: str  # "builtin" or "user"

    @property
    def front(self) -> dict[str, Any]:
        return read_frontmatter(self.path / "personality.md")

    @property
    def description(self) -> str:
        return str(self.front.get("description") or "").strip()

    @property
    def engines(self) -> list[str] | None:
        """The engines this personality is limited to, or None for all."""
        listed = self.front.get("engines")
        if isinstance(listed, str):
            listed = [listed]
        return [str(e).strip().lower() for e in listed] if listed else None

    def supports(self, engine: str) -> bool:
        return self.engines is None or engine in self.engines

    def overlay(self, engine: str) -> str:
        return _body(self.path / "engines" / f"{engine}.md")

    def text(self, engine: str) -> str:
        """The character, plus its overlay for this engine."""
        parts = [_body(self.path / "personality.md"), self.overlay(engine)]
        return "\n\n".join(p for p in parts if p)

    def voice_spec(self, engine: str) -> str | list[str] | None:
        """"all", a list of voice keys, or None (use the engine's default).
        voices.yaml wins; a `voices:` list in the front matter applies to
        every engine."""
        spec: Any = None
        vfile = self.path / "voices.yaml"
        if vfile.is_file():
            try:
                data = yaml.safe_load(vfile.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError):
                data = {}
            if isinstance(data, dict):
                spec = data.get(engine, data.get("default"))
            elif isinstance(data, (str, list)):  # one spec for every engine
                spec = data
        if spec is None:
            spec = self.front.get("voices")
        if isinstance(spec, str):
            return "all" if spec.strip().lower() == "all" else [spec]
        if isinstance(spec, list):
            return [str(s) for s in spec]
        return None

    def cold_open_file(self) -> Path | None:
        path = self.path / "cold-open.yaml"
        return path if path.is_file() else None


def find(name: str) -> Personality | None:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    for base, source in _bases():
        if (base / name / "personality.md").is_file():
            return Personality(name, base / name, source)
    return None


def all_personalities() -> list[Personality]:
    found: dict[str, Personality] = {}
    for base, source in reversed(_bases()):  # user folders override built-in ones
        if base.is_dir():
            for p in sorted(base.glob("*/personality.md")):
                found[p.parent.name] = Personality(p.parent.name, p.parent, source)
    return [found[k] for k in sorted(found)]


def names() -> list[str]:
    return [p.name for p in all_personalities()]
