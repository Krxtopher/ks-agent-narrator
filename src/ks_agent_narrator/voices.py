"""Voice catalogs: each engine's built-in voices plus the user's own, and the
loudness gains that make every voice about equally loud.

The user's voices live in ~/.config/ks-agent-narrator/voices/<engine>.yaml, in the
same format as an engine's voices.yaml. They join every personality's pool,
and are marked user-provided. A user voice whose id is already built in is
ignored; one whose key is taken is renamed with a "-user" suffix.

Loudness: `measure()` synthesizes the same neutral sample with each voice,
measures its integrated loudness (EBU R128, via ffmpeg's ebur128 filter),
and stores loudness, peak and gain_db on the voice. gain_db moves each voice
toward one target, by default the median of the built-in voices, so adding
your own voices never shifts the shipped gains. Playback applies gain_db.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import re
import shutil
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from ks_agent_narrator import paths
from ks_agent_narrator.engines.base import PCM, Engine, EngineError, Voice, find_voice, load_voice_file

GENDERS = ("male", "female", "non-binary")

USER_FILE_HEADER = """\
# Your own voices for this engine. They join every personality's pool.
# Same fields as the engine's built-in voices.yaml:
#   id (required), name, gender (male | female | non-binary), accent, age,
#   notes, and loudness / peak / gain_db (written by `ks-agent-narrate voices measure`).
# Add one with `ks-agent-narrate voices add <id> --engine <engine>`.
"""


# ─── Catalog ────────────────────────────────────────────────────────────────


def builtin_file(engine: Engine) -> Path | None:
    """The engine's shipped voices.yaml, next to its module."""
    try:
        path = Path(inspect.getfile(type(engine))).resolve().parent / "voices.yaml"
    except (TypeError, OSError):
        return None
    return path if path.is_file() else None


def user_file(engine_name: str) -> Path:
    safe = "".join(c for c in engine_name if c.isalnum() or c in "-_") or "engine"
    return paths.config_dir() / "voices" / f"{safe}.yaml"


def user_voices(engine_name: str) -> list[Voice]:
    try:
        return load_voice_file(user_file(engine_name), source="user")
    except Exception:  # a broken user file must not stop the narrator
        return []


def catalog(engine: Engine) -> list[Voice]:
    """Built-in voices, then the user's."""
    voices = list(engine.voices())
    ids = {v.id for v in voices}
    keys = {v.key for v in voices}
    for v in user_voices(engine.name):
        if v.id in ids:
            continue
        if v.key in keys:
            v = dataclasses.replace(v, key=f"{v.key}-user")
        voices.append(v)
        ids.add(v.id)
        keys.add(v.key)
    return voices


def resolve(query: str, engine: Engine) -> Voice | None:
    """A voice by key, name, first name or id; or a raw id the engine accepts."""
    voice = find_voice(query, catalog(engine))
    if voice is None and hasattr(engine, "voice_from_id"):
        voice = engine.voice_from_id(query.strip())
    return voice


# ─── The user's voices ──────────────────────────────────────────────────────


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "-", text.lower()).strip("-_")


def _yaml_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False) if isinstance(value, str) else str(value)


def add_user_voice(engine: Engine, voice_id: str, key: str | None = None, **fields: Any) -> Voice:
    """Append a voice to the user's file for this engine. Missing details are
    looked up with the engine's lookup_voice() when it has one. Raises
    ValueError with a plain message."""
    voice_id = voice_id.strip()
    if not voice_id:
        raise ValueError("a voice id is required")
    if any(v.id == voice_id for v in engine.voices()):
        raise ValueError("that voice is already built in")
    existing = user_voices(engine.name)
    if any(v.id == voice_id for v in existing):
        raise ValueError("that voice is already in your voices")
    if hasattr(engine, "lookup_voice"):
        found = engine.lookup_voice(voice_id) or {}
        for k, v in found.items():
            if fields.get(k) is None:
                fields[k] = v
    gender = fields.get("gender")
    if gender and gender not in GENDERS:
        raise ValueError(f"gender must be one of {', '.join(GENDERS)}")
    name = fields.get("name") or voice_id
    taken = {v.key for v in engine.voices()} | {v.key for v in existing}
    base = _slug(key or fields.get("key") or name.split()[0]) or _slug(voice_id) or "voice"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}-{n}", n + 1
    entry = [f"{key}:", f"  id: {_yaml_value(voice_id)}"]
    for field in ("name", "gender", "accent", "age", "notes"):
        if fields.get(field):
            entry.append(f"  {field}: {_yaml_value(fields[field])}")
    path = user_file(engine.name)
    paths.ensure_dir(path.parent)
    text = path.read_text(encoding="utf-8") if path.exists() else USER_FILE_HEADER
    if not text.endswith("\n"):
        text += "\n"
    path.write_text(text + "\n" + "\n".join(entry) + "\n", encoding="utf-8")
    return next(v for v in user_voices(engine.name) if v.key == key)


def remove_user_voice(engine_name: str, query: str) -> Voice:
    path = user_file(engine_name)
    voice = find_voice(query, user_voices(engine_name))
    if voice is None:
        raise ValueError(f"no voice of yours called {query!r}")
    out, skipping = [], False
    for line in path.read_text(encoding="utf-8").split("\n"):
        top = re.match(r"^([A-Za-z0-9][A-Za-z0-9_-]*):\s*$", line)
        if top:
            skipping = top.group(1).lower() == voice.key
        elif skipping and line.strip() and not line.startswith(" "):
            skipping = False
        if not skipping:
            out.append(line)
    path.write_text(re.sub(r"\n{3,}", "\n\n", "\n".join(out)), encoding="utf-8")
    return voice


# ─── Loudness ───────────────────────────────────────────────────────────────

SAMPLE_TEXT = ("Here's a quick update on the build. The tests finished a few minutes ago, "
               "and most of them passed. I'll look into the two that failed and report back shortly.")
DEFAULT_MAX_BOOST = 16.0  # dB; the true-peak ceiling is what really prevents clipping
MAX_CUT = 12.0  # dB
PEAK_CEILING = -1.0  # dBTP
FIELDS = ("loudness", "peak", "gain_db")


def gain_for(loudness: float, peak: float, target: float, max_boost: float = DEFAULT_MAX_BOOST) -> float:
    gain = min(target - loudness, max_boost, PEAK_CEILING - peak)
    return round(max(gain, -MAX_CUT), 1)


def median(values: list[float]) -> float:
    values = sorted(values)
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _wav(pcm: bytes, rate: int, channels: int) -> bytes:
    block = channels * 2
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * block, block, 16)
            + b"data" + struct.pack("<I", len(pcm)) + pcm)


def sample_file(engine: Engine, voice: Voice, settings: dict) -> Path:
    """Synthesize (or reuse) the measuring sample for a voice."""
    tag = _slug(str(settings.get("model_id") or "default"))
    path = paths.cache_dir() / "loudness" / engine.name / tag / f"{_slug(voice.id) or 'voice'}.audio"
    if path.exists() and path.stat().st_size > 0:
        return path
    paths.ensure_dir(path.parent)
    from ks_agent_narrator.tags import prepare

    stream = engine.synthesize(prepare(SAMPLE_TEXT, engine.tag_support(settings)), voice, settings)
    data = b"".join(c for c in stream.chunks if c)
    if stream.format == PCM:
        data = _wav(data, int(stream.sample_rate or 24000), stream.channels)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


def measure_file(path: Path) -> tuple[float, float]:
    """(integrated loudness in LUFS, true peak in dBTP) using ffmpeg."""
    result = subprocess.run(
        ["ffmpeg", "-nostats", "-hide_banner", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, check=False)
    summary = result.stderr[result.stderr.rfind("Summary:"):]
    loud = re.search(r"I:\s+(-?[\d.]+|-inf) LUFS", summary)
    peak = re.search(r"True peak:\s+Peak:\s+(-?[\d.]+|-inf) dBFS", summary)
    if not loud or "inf" in loud.group(1):
        raise RuntimeError(f"couldn't measure {path.name}: {result.stderr[-300:]}")
    return float(loud.group(1)), float(peak.group(1)) if peak and "inf" not in peak.group(1) else -99.0


def write_measurements(path: Path, results: dict[str, tuple[float, float, float]]) -> None:
    """Set loudness, peak and gain_db on each voice key in results, editing
    the file in place so its comments and layout survive."""
    lines = path.read_text(encoding="utf-8").split("\n")
    out: list[str] = []
    key = None
    pending: tuple | None = None

    def flush() -> None:
        if pending is not None:
            out.extend(f"  {field}: {value}" for field, value in zip(FIELDS, pending))

    for line in lines:
        top = re.match(r"^([A-Za-z0-9][A-Za-z0-9_-]*):\s*$", line)
        if top or (line.strip() == "" and key is not None):
            flush()
            pending = None
            key = top.group(1).lower() if top else None
            if key in results:
                pending = results[key]
            out.append(line)
            continue
        if key in results and re.match(r"^  (loudness|peak|gain_db):", line):
            continue
        out.append(line)
    flush()
    path.write_text("\n".join(out), encoding="utf-8")


def measure(engine: Engine, settings: dict, chosen: list[Voice], *, target: float | None = None,
            max_boost: float = DEFAULT_MAX_BOOST, dry_run: bool = False, jobs: int = 4,
            write_builtin: bool = False, show_all: bool = True, out: Callable[[str], None] = print) -> int:
    """Measure the chosen voices and recompute every measured voice's gain.
    Writes the user's file, and the shipped catalog only with write_builtin
    (a maintainer task). Returns the number of failures."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is needed to measure loudness (on macOS: `brew install ffmpeg`).")
    every = catalog(engine)
    by_id = {v.id: v for v in every}
    measured = {v.id: (v.loudness, v.peak if v.peak is not None else -99.0) for v in every if v.loudness is not None}

    def work(voice: Voice):
        try:
            return voice, measure_file(sample_file(engine, voice, settings)), None
        except (EngineError, RuntimeError, OSError) as e:
            return voice, None, e

    failures = 0
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for voice, result, error in pool.map(work, chosen):
            if error:
                failures += 1
                out(f"  {voice.key:<20} FAILED: {error}")
            else:
                measured[voice.id] = (round(result[0], 1), round(result[1], 1))
                by_id.setdefault(voice.id, voice)
    if not measured:
        out("No voices measured.")
        return failures
    builtin = [loud for vid, (loud, _) in measured.items() if by_id[vid].source != "user"]
    target = target if target is not None else round(median(builtin or [l for l, _ in measured.values()]), 1)
    results = {vid: (loud, peak, gain_for(loud, peak, target, max_boost)) for vid, (loud, peak) in measured.items()}
    shown = results if show_all else {v.id: results[v.id] for v in chosen if v.id in results}
    for vid in sorted(shown, key=lambda v: results[v][0]):
        loud, peak, gain = results[vid]
        v = by_id[vid]
        mark = "  (yours)" if v.source == "user" else ""
        out(f"  {v.key:<20} {loud:6.1f} LUFS  peak {peak:5.1f} dBTP  gain {gain:+5.1f} dB{mark}")
    out(f"Target {target} LUFS.")
    if dry_run:
        return failures
    files = [(user_file(engine.name), "user")]
    if write_builtin and builtin_file(engine):
        files.append((builtin_file(engine), "builtin"))
    for path, source in files:
        current = load_voice_file(path, source) if path.exists() else []
        part = {v.key: results[v.id] for v in current
                if v.id in results and (v.loudness, v.peak, v.gain_db) != results[v.id]}
        if part:
            write_measurements(path, part)
            out(f"Wrote loudness, peak and gain_db for {len(part)} voice(s) to {path}.")
    return failures
