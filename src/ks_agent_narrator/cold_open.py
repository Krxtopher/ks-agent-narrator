"""The orchestrated cold open: a radio-show opening with a music bed that
ducks under spoken segments, on any engine.

A personality opts in with cold-open.yaml beside its personality.md:

    music: cold-open-music.mp3   # relative to the yaml file
    music_volume: 0.8            # 0..1
    loop: true                   # loop the music if the open outlasts it
    segments:
      - {type: music-only, duration: 2.5}
      - {type: speech, duck_volume: 0.25, text: "{teaser}"}
      - {type: fade-out, duration: 2.5}

Placeholders: {teaser}, {workspace}, {agent}.

The cold open joins the speech queue as one final entry. When its turn comes,
every speech segment is synthesized in parallel while the music starts. A
numpy mixer renders the mix block by block and streams it to the same audio
player as ordinary lines, so stopping works the same way. The player's pipe
paces the mixer, so a slow segment simply gets more music before it.
"""

from __future__ import annotations

import re
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import yaml

from ks_agent_narrator import audio, bus
from ks_agent_narrator.engines.base import PCM, AudioStream, Engine, EngineError, Voice
from ks_agent_narrator.tags import prepare

RATE = 44100
CHANNELS = 2
BLOCK = 2048  # frames per mixed block (~46 ms)
RAMP = 0.4  # seconds for a duck or an unduck
BREATH = 0.15  # seconds held after speech before the music swells back
SEGMENT_TIMEOUT = 30.0  # longest wait for one segment's speech
TYPES = ("music-only", "speech", "fade-out")

CLIENT_NAMES = {
    "claude-code": "Claude Code", "claude-ai": "Claude", "claude": "Claude", "kiro": "Kiro",
    "codex": "Codex", "codex-mcp-client": "Codex", "cursor": "Cursor", "cursor-vscode": "Cursor",
}


class ColdOpenError(Exception):
    pass


def agent_name(client_name: str | None) -> str:
    """A speakable name for the MCP client, e.g. "Claude Code"."""
    if not client_name:
        return "your assistant"
    key = client_name.strip().lower()
    if key in CLIENT_NAMES:
        return CLIENT_NAMES[key]
    return re.sub(r"[-_]+", " ", client_name).strip().title()


@dataclass
class Spec:
    path: Path
    music: Path
    music_volume: float
    loop: bool
    segments: list[dict[str, Any]] = field(default_factory=list)


def find(personality_dir: Path | None) -> Path | None:
    if personality_dir is None:
        return None
    path = personality_dir / "cold-open.yaml"
    return path if path.is_file() else None


def _volume(value: Any, default: float) -> float:
    try:
        return min(1.0, max(0.0, float(value if value is not None else default)))
    except (TypeError, ValueError):
        raise ColdOpenError(f"volume {value!r} must be a number from 0 to 1") from None


def load(path: Path) -> Spec:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise ColdOpenError(f"Couldn't read {path}: {e}") from None
    if not isinstance(raw, dict) or not raw.get("music"):
        raise ColdOpenError(f"{path} needs a `music:` file.")
    music = (path.parent / str(raw["music"])).resolve()
    if path.parent.resolve() not in music.parents or not music.is_file():
        raise ColdOpenError(f"The cold open's music file {raw['music']!r} isn't beside {path.name}.")
    segments = raw.get("segments") or []
    if not isinstance(segments, list) or not segments:
        raise ColdOpenError(f"{path} has no segments.")
    for i, seg in enumerate(segments, 1):
        if not isinstance(seg, dict) or seg.get("type") not in TYPES:
            raise ColdOpenError(f"Segment {i} in {path.name} needs a type: {', '.join(TYPES)}.")
    return Spec(path=path, music=music, music_volume=_volume(raw.get("music_volume"), 0.8),
                loop=bool(raw.get("loop", True)), segments=segments)


class _Values(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def fill(template: str, values: dict[str, str]) -> str:
    """Fill {placeholders}; unknown ones stay as written."""
    try:
        return str(template).format_map(_Values(values))
    except (ValueError, IndexError):
        return str(template)


# ─── Mixing ─────────────────────────────────────────────────────────────────


def prepare_speech(engine: Engine, voice: Voice, settings: dict, text: str):
    """Synthesize one segment and return stereo float samples at RATE."""
    text = prepare(text, engine.tag_support(settings))
    if not text:
        return None
    samples, rate = audio.decode(engine.synthesize(text, voice, settings))
    samples = audio.channels(audio.resample(samples, rate, RATE), CHANNELS)
    return audio.apply_gain(samples, voice.gain_db)


class Mixer:
    """Renders the cold open as pcm_s16le blocks."""

    def __init__(self, music, music_volume: float, loop: bool) -> None:
        import numpy as np

        self.np = np
        self.music = music
        self.full = music_volume
        self.loop = loop
        self.pos = 0
        self.gain = music_volume
        self.target = music_volume
        self.step = 0.0

    def ramp(self, target: float, seconds: float) -> None:
        self.target = target
        frames = max(1, int(seconds * RATE))
        self.step = abs(target - self.gain) / frames

    def _music(self, n: int):
        np = self.np
        out = np.zeros((n, CHANNELS), dtype=np.float32)
        total = len(self.music)
        filled = 0
        while filled < n and total:
            if self.pos >= total:
                if not self.loop:
                    break
                self.pos = 0
            take = min(n - filled, total - self.pos)
            out[filled:filled + take] = self.music[self.pos:self.pos + take]
            self.pos += take
            filled += take
        return out

    def _envelope(self, n: int):
        np = self.np
        if self.gain == self.target or self.step == 0:
            self.gain = self.target
            return np.full(n, self.gain, dtype=np.float32)
        direction = 1.0 if self.target > self.gain else -1.0
        env = self.gain + direction * self.step * np.arange(1, n + 1, dtype=np.float32)
        env = np.minimum(env, self.target) if direction > 0 else np.maximum(env, self.target)
        self.gain = float(env[-1])
        return env.astype(np.float32)

    def block(self, n: int = BLOCK, speech=None) -> bytes:
        mixed = self._music(n) * self._envelope(n)[:, None]
        if speech is not None:
            mixed[:len(speech)] += speech
        return audio.to_pcm(mixed)

    def frames(self, seconds: float, speech=None) -> Iterator[bytes]:
        """Blocks covering seconds of music (with speech overlaid if given)."""
        total = int(seconds * RATE) if speech is None else len(speech)
        done = 0
        while done < total:
            n = min(BLOCK, total - done)
            yield self.block(n, None if speech is None else speech[done:done + n])
            done += n


def render(spec: Spec, speech: dict[int, Future], failures: list[str]) -> Iterator[bytes]:
    """The whole cold open as PCM blocks. speech maps segment index to a
    future of samples; a failed segment is skipped and noted in failures."""
    music, rate = audio.read_file(str(spec.music))
    music = audio.channels(audio.resample(music, rate, RATE), CHANNELS)
    mix = Mixer(music, spec.music_volume, spec.loop)
    faded = False
    for i, seg in enumerate(spec.segments):
        kind = seg["type"]
        if kind == "music-only":
            yield from mix.frames(float(seg.get("duration", 2.0)))
        elif kind == "speech":
            future = speech.get(i)
            if future is None:
                continue
            waited = 0.0
            while not future.done() and waited < SEGMENT_TIMEOUT:
                yield mix.block()  # keep the music going; the pipe paces this
                waited += BLOCK / RATE
            try:
                samples = future.result(timeout=0)
            except Exception as e:  # skip the segment, keep the show going
                failures.append(str(e) if isinstance(e, EngineError) else f"{type(e).__name__}: {e}")
                continue
            if samples is None or not len(samples):
                continue
            mix.ramp(_volume(seg.get("duck_volume"), 0.15), RAMP)
            yield from mix.frames(0, speech=samples)
            yield from mix.frames(BREATH)
            mix.ramp(mix.full, RAMP)
            yield from mix.frames(RAMP)
        elif kind == "fade-out":
            seconds = float(seg.get("duration", 2.5))
            mix.ramp(0.0, seconds)
            yield from mix.frames(seconds)
            faded = True
            break
    if not faded:
        mix.ramp(0.0, 0.5)
        yield from mix.frames(0.5)


@dataclass
class ColdOpen:
    """A Speaker job: wait for the queue, then play the whole cold open."""

    entry_id: str
    text: str  # the teaser, for failure messages
    engine: Engine
    voice: Voice
    settings: dict
    spec: Spec
    values: dict[str, str]

    def run(self) -> bool:
        from ks_agent_narrator.playback import play

        with bus.turn(self.entry_id) as t:
            if t.skip:
                return False
            values = dict(self.values, teaser=t.prefix(self.values.get("teaser", "")))
            failures: list[str] = []
            pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ks-agent-narrator-cold-open")
            try:
                futures = {i: pool.submit(prepare_speech, self.engine, self.voice, self.settings,
                                          fill(seg.get("text", ""), values))
                           for i, seg in enumerate(self.spec.segments) if seg["type"] == "speech"}
                stream = AudioStream(format=PCM, chunks=render(self.spec, futures, failures),
                                     sample_rate=RATE, channels=CHANNELS)
                play(stream, 0.0, on_start=lambda pid: bus.set_player(self.entry_id, pid),
                     cancelled=lambda: not bus.exists(self.entry_id))
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            if failures:
                raise EngineError(f"the cold open skipped {len(failures)} spoken part(s): {failures[0]}")
        return True
