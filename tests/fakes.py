"""A fake engine for tests: no network, no credits.

synthesize() "speaks" by yielding the text as bytes, so the fake player can
log exactly what would have been heard. A line containing FAIL raises an
EngineError; one containing SLOW streams slowly.
"""

from __future__ import annotations

import os
import time

from ks_agent_narrator.engines.base import PCM, AudioStream, EngineError, Problem, TagSupport, Voice

VOICES = [
    Voice(id="v-anna", key="anna", name="Anna", gender="female", accent="british"),
    Voice(id="v-bert", key="bert", name="Bert Lee", gender="male", accent="american"),
    Voice(id="v-cleo", key="cleo", name="Cleo", gender="non-binary", accent="irish"),
]


class FakeEngine:
    name = "fake"

    def settings_schema(self):
        return {"voice": {"type": "string", "default": "random", "description": "voice"},
                "tags": {"type": "boolean", "default": True, "description": "pass tags through"}}

    def voices(self):
        return list(VOICES)

    def tag_support(self, settings):
        return TagSupport("passthrough" if settings.get("tags") else "strip")

    def steering(self, settings):
        return "# Fake engine\n\nFake steering."

    def preflight(self, settings, *, live):
        if os.environ.get("FAKE_ENGINE_BROKEN"):
            return [Problem("The fake engine is broken.", "Unset FAKE_ENGINE_BROKEN.")]
        return []

    def synthesize(self, text, voice, settings):
        if "FAIL" in text:
            raise EngineError("the fake engine refused")
        slow = "SLOW" in text

        def chunks():
            payload = f"{voice.key}|{text}".encode()
            for i in range(0, len(payload), 4):
                if slow:
                    time.sleep(0.2)
                yield payload[i:i + 4]

        return AudioStream(format="mp3", chunks=chunks())


class FakePcmEngine(FakeEngine):
    """Speaks a quiet tone as raw PCM: 0.05 s per word at 24 kHz mono.
    FAIL raises; PENDING makes the voice model "download" (a retry problem)."""

    name = "fakepcm"

    def preflight(self, settings, *, live):
        if os.environ.get("FAKE_ENGINE_PENDING"):
            return [Problem("The fake model is downloading (40%).", "Call narrator_start again.", retry=True)]
        return []

    def synthesize(self, text, voice, settings):
        import numpy as np

        if "FAIL" in text:
            raise EngineError("the fake engine refused")
        n = int(0.05 * 24000 * max(1, len(text.split())))
        tone = (0.1 * np.sin(np.arange(n) / 10.0) * 32767).astype("<i2").tobytes()
        return AudioStream(format=PCM, chunks=iter([tone[i:i + 4800] for i in range(0, len(tone), 4800)]),
                           sample_rate=24000, channels=1)
