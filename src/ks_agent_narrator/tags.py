"""Audio tags across engines.

Personalities and the model may write [tags] such as [pause] or [sighs].
Before synthesis, prepare() rewrites each line for the engine, so no engine
ever reads a tag aloud:

- passthrough (ElevenLabs v3/v4): unchanged; tags are freeform directions.
- strip (Kokoro, ElevenLabs v2): pause tags become punctuation; the rest go.
- ssml (Polly): the line becomes an SSML body, escaped. Pause tags become
  <break>; a few delivery tags at the start of a sentence wrap that sentence
  in <prosody> (rate and volume are all Polly's generative engine accepts,
  and only around whole sentences); the rest go.
"""

from __future__ import annotations

import re
from xml.sax.saxutils import escape

from ks_agent_narrator.engines.base import TagSupport

TAG = re.compile(r"\[([A-Za-z][A-Za-z ,'-]{0,40})\]")

# Tag name -> pause length in milliseconds.
PAUSES = {
    "pause": 500, "beat": 300, "short pause": 300, "brief pause": 300, "long pause": 1000,
    "dramatic pause": 800, "breath": 300, "inhales": 300, "exhales": 300,
}

# Tag name -> <prosody> attributes, for Polly. Applied to the sentence the tag starts.
POLLY_SENTENCE = {
    "softly": 'volume="soft"', "quietly": 'volume="soft"', "whispers": 'volume="x-soft"',
    "whispering": 'volume="x-soft"', "barely audible": 'volume="x-soft"',
    "slowly": 'rate="slow"', "drawn out": 'rate="slow"', "deliberately": 'rate="slow"',
    "rushed": 'rate="fast"', "quickly": 'rate="fast"', "hurriedly": 'rate="fast"',
    "loudly": 'volume="loud"', "shouts": 'volume="x-loud"', "shouting": 'volume="x-loud"',
}

_SENTENCE_END = re.compile(r"[.!?…]+[\"')\]]*(?=\s|$)")


def _name(match: re.Match) -> str:
    return re.sub(r"\s+", " ", match.group(1).strip().lower())


def tags_in(text: str) -> list[str]:
    return [_name(m) for m in TAG.finditer(text)]


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    return text.strip()


def strip(text: str) -> str:
    """Remove every tag; pause tags leave an ellipsis behind."""
    def repl(m: re.Match) -> str:
        return " ... " if _name(m) in PAUSES else " "

    while (last := list(TAG.finditer(text))) and last[-1].end() == len(text.rstrip()) and _name(last[-1]) in PAUSES:
        text = text[:last[-1].start()]  # a pause at the very end has nothing to separate
    out = TAG.sub(repl, text)
    out = re.sub(r"([.!?,;:…])\s*\.\.\.", r"\1..", out)  # "Done. [pause]" -> "Done..."
    out = re.sub(r"(\.\.\.\s*){2,}", "... ", out)
    out = re.sub(r"\.{4,}", "...", out)
    out = _tidy(out)
    out = re.sub(r"^(\.\.\.\s*)+", "", out)  # nothing to pause after
    return re.sub(r"\s*\.\.\.$", "...", out).strip()


def to_ssml(text: str) -> str:
    """The line as an escaped SSML body (no <speak> wrapper), for Polly."""
    out: list[str] = []
    open_prosody = False
    at_sentence_start = True

    def plain(chunk: str) -> None:
        nonlocal open_prosody, at_sentence_start
        if not chunk:
            return
        if open_prosody:
            end = _SENTENCE_END.search(chunk)
            if end:
                out.append(escape(chunk[:end.end()]) + "</prosody>")
                open_prosody = False
                chunk = chunk[end.end():]
        out.append(escape(chunk))
        stripped = chunk.strip()
        if stripped:
            at_sentence_start = bool(_SENTENCE_END.search(stripped[-3:] + " "))

    pos = 0
    for m in TAG.finditer(text):
        plain(text[pos:m.start()])
        pos = m.end()
        name = _name(m)
        if name in PAUSES:
            out.append(f' <break time="{PAUSES[name]}ms"/> ')
        elif name in POLLY_SENTENCE and at_sentence_start:
            if open_prosody:
                out.append("</prosody>")
            out.append(f"<prosody {POLLY_SENTENCE[name]}>")
            open_prosody = True
        else:
            out.append(" ")
    plain(text[pos:])
    if open_prosody:
        out.append("</prosody>")
    body = re.sub(r"[ \t]{2,}", " ", "".join(out))
    body = re.sub(r"<prosody [^>]*>\s*</prosody>", "", body)
    body = re.sub(r"(<prosody [^>]*>)\s+", r"\1", body)
    body = re.sub(r"\s+(</prosody>)", r"\1", body)
    body = re.sub(r"\s+([,.!?;:])", r"\1", body)
    body = re.sub(r"^(\s*<break [^>]*/>)+|(<break [^>]*/>\s*)+$", "", body.strip())  # nothing to pause between
    return body.strip()


def prepare(text: str, support: TagSupport) -> str:
    """The line ready for the engine, per its TagSupport mode."""
    if support.mode == "passthrough":
        return text.strip()
    if support.mode == "ssml":
        return to_ssml(text)
    return strip(text)
