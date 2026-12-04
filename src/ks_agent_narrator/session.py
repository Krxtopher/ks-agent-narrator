"""One narrator session: its id, name, engine, settings, personality and voice.

The MCP server keeps a Session in memory for the life of the conversation, so
the voice never depends on writable temp files. The voice is also recorded in
the queue's session file, so other narrators can avoid drawing it and a
`ks-agent-narrate say --session` can reuse it.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ks_agent_narrator import bus, config, engines, paths, personalities, voices
from ks_agent_narrator.engines.base import Engine, Voice, find_voice

RANDOM = "random"
DEFAULT_NAME = "the assistant"


class SessionError(Exception):
    pass


def personality_dir(name: str) -> Path | None:
    p = personalities.find(name)
    return p.path if p else None


# ─── Voices ─────────────────────────────────────────────────────────────────


resolve_voice = voices.resolve


def voice_pool(personality: str, engine: Engine) -> list[Voice]:
    """The voices a session can draw: the ones the personality lists (or all
    built-in voices for "all"), plus every one of the user's own voices. A
    personality that lists none gets the engine's default voice."""
    catalog = voices.catalog(engine)
    builtin = [v for v in catalog if v.source != "user"]
    p = personalities.find(personality)
    listed = p.voice_spec(engine.name) if p else None
    pool: list[Voice] = []
    if listed == "all":
        pool = list(builtin)
    else:
        for name in listed or []:
            voice = find_voice(str(name), builtin)
            if voice and voice not in pool:
                pool.append(voice)
    if not pool:
        fallback = find_voice(getattr(engine, "default_voice", ""), builtin)
        pool = [fallback] if fallback else builtin[:1]
    pool += [v for v in catalog if v.source == "user" and v not in pool]
    return pool


def _last_voice_file(engine: str) -> Path:
    return paths.ensure_dir(paths.cache_dir()) / f"last-voice-{engine}.json"


def draw_voice(session_id: str, engine: Engine, settings: dict, personality: str) -> tuple[Voice, str]:
    """This session's voice and how it was chosen. A pinned voice wins;
    otherwise draw at random, avoiding voices other active narrators use and
    the voice the previous session drew, as long as another is left."""
    pinned = str(settings.get("voice") or RANDOM)
    if pinned.lower() != RANDOM:
        voice = resolve_voice(pinned, engine)
        if voice is None:
            raise SessionError(f"config.yaml pins an unknown {engine.name} voice: {pinned!r}.")
        return voice, "pinned in config.yaml"
    pool = voice_pool(personality, engine)
    if not pool:
        raise SessionError(f"The {engine.name} engine has no voices.")
    if len(pool) == 1:
        return pool[0], "the personality's only voice"
    avoid: set[str] = set()
    try:
        avoid = {s["voice_id"] for s in bus.active_sessions(exclude=session_id)
                 if s.get("engine") == engine.name and s.get("voice_id")}
        last = json.loads(_last_voice_file(engine.name).read_text(encoding="utf-8"))
        avoid.add(last.get("id", ""))
    except (OSError, ValueError, AttributeError):
        pass
    fresh = [v for v in pool if v.id not in avoid]
    voice = secrets.choice(fresh or pool)
    try:
        _last_voice_file(engine.name).write_text(json.dumps({"id": voice.id}), encoding="utf-8")
    except OSError:
        pass
    return voice, f"drawn at random from {len(pool)} voices"


# ─── Session ────────────────────────────────────────────────────────────────


@dataclass
class Session:
    id: str
    engine: Engine
    settings: dict[str, Any]
    personality: str
    voice: Voice
    voice_how: str = ""
    name: str = DEFAULT_NAME
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, engine_name: str | None = None, name: str | None = None,
               session_id: str | None = None, personality: str | None = None) -> "Session":
        """Load config, pick the engine and voice, and register the session.
        Raises SessionError or config.ConfigError with a plain message."""
        cfg = config.load()
        engine_name = engine_name or cfg["engine"]
        try:
            engine = engines.get(engine_name)
        except KeyError:
            raise SessionError(f"Unknown engine {engine_name!r}. Choose one of: {', '.join(engines.names())}.") from None
        personality = str(personality or cfg["personality"])
        found = personalities.find(personality)
        if found is None:
            raise SessionError(f"Unknown personality {personality!r}. Available: {', '.join(personalities.names())}.")
        if not found.supports(engine.name):
            raise SessionError(f"The {personality} personality only works with {', '.join(found.engines or [])}, "
                               f"not {engine.name}.")
        settings = config.engine_settings(cfg, engine.name, engine.settings_schema())
        sid = session_id or bus.new_session_id()
        stored = bus.read_session(sid) if session_id else None
        voice, how = None, ""
        if stored and stored.get("engine") == engine.name and stored.get("voice_id"):
            voice = resolve_voice(stored["voice_id"], engine)
            how = "kept from earlier in this session"
        if voice is None:
            voice, how = draw_voice(sid, engine, settings, personality)
        session = cls(id=sid, engine=engine, settings=settings, personality=personality, voice=voice,
                      voice_how=how, name=bus.clean_name(name) or (stored or {}).get("name") or DEFAULT_NAME)
        session.register()
        return session

    def register(self) -> None:
        bus.touch_session(self.id, name=self.name, engine=self.engine.name, voice_id=self.voice.id)

    def rename(self, name: str | None) -> None:
        cleaned = bus.clean_name(name)
        if cleaned and cleaned != self.name:
            self.name = cleaned
            self.register()

    def set_voice(self, query: str) -> Voice:
        voice = resolve_voice(query, self.engine)
        if voice is None:
            raise SessionError(f"Unknown {self.engine.name} voice {query!r}. List them with narrator_voices.")
        self.voice, self.voice_how = voice, "chosen in this session"
        self.register()
        return voice
