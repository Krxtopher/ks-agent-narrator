"""What the narrator says, and what the model is told, when the user hasn't
chosen an engine and the built-in default (Kokoro) applies.

The spoken line stays short: which engine, that it runs locally, and an
offer to switch. The list of engines goes in the text only.
"""

from __future__ import annotations

import importlib.util

from ks_agent_narrator import config, engines

LABELS = {"kokoro": "Kokoro", "polly": "Amazon Polly", "elevenlabs": "ElevenLabs"}
ABOUT = {
    "kokoro": "runs locally on this computer, offline, with no account",
    "polly": "Amazon Polly in the cloud, using the user's AWS credentials",
    "elevenlabs": "the most expressive voices, in the cloud; needs an ElevenLabs API key",
}
# Fallbacks when the default engine isn't installed (a lighter install).
PREFERENCE = ["kokoro", "polly", "elevenlabs"]
_MODULES = {"kokoro": "kokoro_onnx", "polly": "boto3", "elevenlabs": "httpx"}


def installed(name: str) -> bool:
    module = _MODULES.get(name)
    return module is None or importlib.util.find_spec(module) is not None


def default_engine() -> str:
    """Kokoro, or the first installed engine if this install lacks it."""
    if installed(config.DEFAULT_ENGINE):
        return config.DEFAULT_ENGINE
    for name in PREFERENCE:
        if installed(name):
            return name
    return config.DEFAULT_ENGINE


def spoken_line(engine: str) -> str:
    label = LABELS.get(engine, engine)
    if engine == "kokoro":
        return (f"I'm narrating with {label}, which processes everything locally on this computer. "
                "Would you like a different engine?")
    return f"I'm narrating with {label}. Would you like a different engine?"


def _status(name: str) -> str:
    try:
        engine = engines.get(name)
        settings = config.engine_settings(config.load(), name, engine.settings_schema())
        problems = engine.preflight(settings, live=False)
    except Exception:  # describing the options must never break narrator_start
        return "status unknown"
    return "ready" if not problems else f"not ready: {problems[0].summary}"


def instructions(current: str, spoken: str | None) -> str:
    lines = [f"- {name}{' (current)' if name == current else ''}: {ABOUT.get(name, '')} [{_status(name) if name != current else 'ready'}]"
             for name in engines.names() if name in ABOUT]
    said = (f'The narrator has already said aloud: "{spoken}"' if spoken else
            f'Right after the cold open, say exactly this with narrator_speak: "{spoken_line(current)}"')
    return ("## Engine choice\n\n"
            f"The user didn't choose an engine, so the narrator uses {LABELS.get(current, current)} by default. "
            f"{said}\n\n"
            "In your written reply, also ask whether they'd like a different engine, and list these options "
            "(in text only; don't read the list aloud):\n\n" + "\n".join(lines) + "\n\n"
            "If they pick one, call narrator_start again with that engine; it stays for the rest of the "
            "conversation. If they're happy, carry on.")
