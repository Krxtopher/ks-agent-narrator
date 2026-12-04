"""User settings from ~/.config/ks-agent-narrator/config.yaml.

Example:

    engine: kokoro       # the default when nothing sets one
    personality: sassy-assistant
    elevenlabs:
      voice: random        # or a voice key, name, or ElevenLabs voice ID
      model_id: eleven_v4_turbo
      stability: 0.5

The file is re-read on every narrator_start, so edits apply without a restart.
"""

from __future__ import annotations

import os
from typing import Any

import yaml

from ks_agent_narrator import paths

DEFAULT_ENGINE = "kokoro"  # local and offline: needs no account
DEFAULT_PERSONALITY = "default"


class ConfigError(Exception):
    pass


def config_file():
    return paths.config_dir() / "config.yaml"


def load() -> dict[str, Any]:
    path = config_file()
    data: dict[str, Any] = {}
    if path.exists():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            raise ConfigError(f"Couldn't read {path}: {e}") from None
        if not isinstance(data, dict):
            raise ConfigError(f"{path} must be a mapping of settings.")
    if not data.get("engine"):
        from ks_agent_narrator.engine_choice import default_engine

        data["engine"] = os.environ.get("KS_AGENT_NARRATOR_ENGINE") or default_engine()
    data.setdefault("personality", DEFAULT_PERSONALITY)
    return data


def configured_engine() -> str | None:
    """The engine the user set (config.yaml's `engine:`, else
    KS_AGENT_NARRATOR_ENGINE), or None when only the built-in default applies."""
    path = config_file()
    if path.exists():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            raise ConfigError(f"Couldn't read {path}: {e}") from None
        if isinstance(data, dict) and data.get("engine"):
            return str(data["engine"])
    return os.environ.get("KS_AGENT_NARRATOR_ENGINE") or None


def engine_settings(config: dict[str, Any], engine: str, schema: dict[str, dict]) -> dict[str, Any]:
    """The engine's settings: schema defaults, overlaid with config values."""
    raw = config.get(engine) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"'{engine}' in {config_file()} must be a mapping of settings.")
    settings = {key: spec.get("default") for key, spec in schema.items()}
    settings.update({k: v for k, v in raw.items() if v is not None})
    return settings
