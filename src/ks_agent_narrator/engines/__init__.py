"""Engine registry.

Built-in engines are imported lazily. KS_AGENT_NARRATOR_EXTRA_ENGINES adds engines
from other modules ("name=package.module:Class", separated by commas); the
tests use it to plug in a fake engine.
"""

from __future__ import annotations

import importlib
import os

from ks_agent_narrator.engines.base import Engine

BUILTIN = {
    "kokoro": "ks_agent_narrator.engines.kokoro:KokoroEngine",
    "polly": "ks_agent_narrator.engines.polly:PollyEngine",
    "elevenlabs": "ks_agent_narrator.engines.elevenlabs:ElevenLabsEngine",
}


def _specs() -> dict[str, str]:
    specs = dict(BUILTIN)
    for item in os.environ.get("KS_AGENT_NARRATOR_EXTRA_ENGINES", "").split(","):
        name, sep, spec = item.strip().partition("=")
        if sep and name and ":" in spec:
            specs[name] = spec
    return specs


def names() -> list[str]:
    return list(_specs())


def get(name: str) -> Engine:
    spec = _specs().get(name)
    if spec is None:
        raise KeyError(name)
    module, _, cls = spec.partition(":")
    engine = getattr(importlib.import_module(module), cls)()
    if getattr(engine, "name", None) != name:
        raise KeyError(name)
    return engine
