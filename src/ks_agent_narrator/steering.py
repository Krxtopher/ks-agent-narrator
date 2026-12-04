"""Composes the instructions narrator_start returns to the model:

1. Session facts: engine, voice gender and accent, local time, other
   narrators, and whether a cold open is available.
2. Shared rules: when to speak, utterance length, final lines, scope
   (data/steering/*.md, in order).
3. The engine's own guidance (ElevenLabs gets its audio-tag guide; Kokoro
   and Polly get plain-text guidance and no mention of tags).
4. The personality, with its overlay for this engine.

It never contains shell commands, file paths or approval rules, because chat
apps can't use them, and no angle-bracket markup, which Quick rejects.
"""

from __future__ import annotations

import time
from datetime import datetime

from ks_agent_narrator import bus, paths, personalities
from ks_agent_narrator.session import Session, voice_pool


def session_facts(session: Session, spoke_greeting: bool = False) -> str:
    v = session.voice
    pool = voice_pool(session.personality, session.engine)
    found = personalities.find(session.personality)
    lines = [
        f"local_time: {datetime.now().astimezone():%A %Y-%m-%d %H:%M %Z}",
        f"engine: {session.engine.name}" + (f" ({session.settings['model_id']})" if session.settings.get("model_id") else ""),
        f"personality: {session.personality}" + (f" ({found.description})" if found and found.description else ""),
        f"voice: {v.label} ({session.voice_how}{', one of the user’s own voices' if v.source == 'user' else ''})",
        f"voice_gender: {v.gender or 'unspecified'}",
        f"voice_accent: {v.accent or 'unspecified'}",
        f"voice_pool: {len(pool)} voices",
        f"your_name: {session.name}",
        f"greeting: {'already spoken' if spoke_greeting else 'not yet spoken'}",
        "cold_open: " + ("available" if found and found.cold_open_file() else "none"),
    ]
    try:
        others = bus.active_sessions(exclude=session.id)
    except OSError:
        others = []
    if others:
        lines.append("other_narrators:")
        for s in others:
            mins = int((time.time() - s.get("last_seen", 0)) // 60)
            lines.append(f"  - {s.get('name') or '(unnamed)'} ({s.get('engine')}, last spoke {mins} min ago)")
    else:
        lines.append("other_narrators: none")
    return "\n".join(lines)


def compose(session: Session, spoke_greeting: bool = False) -> str:
    rules = "\n\n".join(f.read_text(encoding="utf-8").strip()
                          for f in sorted((paths.data_dir() / "steering").glob("*.md")))
    parts = [
        "The narrator is ready.",
        "## This session\n\n" + session_facts(session, spoke_greeting),
        rules,
    ]
    engine_notes = session.engine.steering(session.settings).strip()
    if engine_notes:
        parts.append(engine_notes)
    character = found.text(session.engine.name) if (found := personalities.find(session.personality)) else ""
    parts.append("----- BEGIN NARRATOR VOICE (spoken lines only) -----\n"
                 + (character or "Use a plain, friendly voice.")
                 + "\n----- END NARRATOR VOICE -----")
    return "\n\n".join(parts) + "\n"
