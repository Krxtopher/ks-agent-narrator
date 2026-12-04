"""Small audio helpers shared by playback, the cold open mixer and the
loudness tool: decoding a stream to samples, resampling, gain, and turning
samples back into raw PCM.

numpy and soundfile are imported only when needed, so ordinary lines (which
go straight from the engine to the player) never load them.
"""

from __future__ import annotations

import io
import struct

from ks_agent_narrator.engines.base import PCM, AudioStream


def wav_header(sample_rate: int, channels: int) -> bytes:
    """A WAV header for a 16-bit stream of unknown length, so a player that
    can't take raw PCM flags still knows the format."""
    block = channels * 2
    unknown = 0xFFFFFFFF
    return (b"RIFF" + struct.pack("<I", unknown) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, sample_rate * block, block, 16)
            + b"data" + struct.pack("<I", unknown))


def decode(stream: AudioStream):
    """The whole stream as float32 samples shaped (frames, channels), and
    its sample rate."""
    import numpy as np

    data = b"".join(c for c in stream.chunks if c)
    if stream.format == PCM:
        usable = len(data) - len(data) % (2 * stream.channels)
        samples = np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
        return samples.reshape(-1, stream.channels), int(stream.sample_rate or 24000)
    return read_file(io.BytesIO(data))


def read_file(source):
    """Decode an audio file (path or file object) with soundfile."""
    import numpy as np
    import soundfile as sf

    samples, rate = sf.read(source, dtype="float32", always_2d=True)
    return np.ascontiguousarray(samples), int(rate)


def resample(samples, rate: int, target: int):
    """Linear-interpolation resampling: plenty for speech and a music bed."""
    import numpy as np

    if rate == target or len(samples) == 0:
        return samples
    n = max(1, int(round(len(samples) * target / rate)))
    old = np.arange(len(samples), dtype=np.float64)
    new = np.linspace(0, len(samples) - 1, n)
    return np.stack([np.interp(new, old, samples[:, c]) for c in range(samples.shape[1])], axis=1).astype(np.float32)


def channels(samples, count: int):
    """Mix down or duplicate channels to count."""
    import numpy as np

    have = samples.shape[1]
    if have == count:
        return samples
    mono = samples.mean(axis=1, keepdims=True) if have > 1 else samples
    return np.repeat(mono, count, axis=1).astype(np.float32)


def apply_gain(samples, gain_db: float):
    import numpy as np

    if not gain_db:
        return samples
    return np.clip(samples * np.float32(10 ** (gain_db / 20)), -1.0, 1.0)


def to_pcm(samples) -> bytes:
    """float32 samples to interleaved signed 16-bit little-endian bytes."""
    import numpy as np

    return (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
