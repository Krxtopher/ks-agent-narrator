"""The ks-agent-narrator MCP server: newline-delimited JSON-RPC over stdio.

Standard library only for the protocol, as in the prototype. The server keeps
the session (id, name, voice) in memory, so each line is one small tool call
with just the text, and plays lines on a background thread so calls return
at once. Failures from that thread are reported by the next tool call.

stdout carries only protocol messages; everything else goes to stderr.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from ks_agent_narrator import __version__, bus, cold_open, config, engines, env, voices
from ks_agent_narrator.engines.base import Problem
from ks_agent_narrator.playback import NO_PLAYER, Line, Speaker
from ks_agent_narrator import engine_choice, personalities
from ks_agent_narrator.session import Session, SessionError, voice_pool
from ks_agent_narrator.steering import compose

SERVER_NAME = "ks-agent-narrator"
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DRAIN_ON_EXIT = 60.0

INSTRUCTIONS = """\
Speaks aloud on the user's computer. When the user asks you to narrate, talk,
speak out loud, or use the narrator, call narrator_start once, then follow the
rules it returns for the rest of the conversation. Speak with narrator_speak;
end every turn with a narrator_speak call that sets final=true. If the user
asks for quiet, call narrator_stop. If the user asks to uninstall the narrator
and you have no ks-agent-narrator skill to follow, tell them to ask a coding
agent they set the narrator up in, such as Claude Code, to uninstall it, or to
run the narrator's uninstall command in Terminal."""


def tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "narrator_start",
            "description": (
                "Start narrating: checks the narrator is ready, draws this session's voice, and returns "
                "the narrator's rules and personality. Call once when the user asks for narration, before "
                "any other narrator tool, and follow what it returns."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "engine": {"type": "string", "enum": engines.names(),
                               "description": "TTS engine. Pass it when the user names one; it then stays for the "
                                              "conversation. To switch engines, call narrator_start again. Omit for "
                                              "the user's default (Kokoro, local, unless they set another)."},
                    "name": {"type": "string",
                             "description": "What you're called mid-sentence, named after your task, e.g. 'the docs agent'."},
                    "personality": {"type": "string",
                                    "description": "Narrator character, when the user names one (e.g. 'tal-parody', "
                                                   "'sassy-assistant'). Omit for the user's default."},
                    "greeting": {"type": "string",
                                 "description": "Optional one-sentence greeting, spoken as soon as the narrator is ready."},
                },
            },
        },
        {
            "name": "narrator_speak",
            "description": (
                "Say one short line aloud (one to three sentences). Returns at once; playback joins the shared "
                "speech queue. Set final=true on the last line of every turn."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "The line to speak, in the narrator's voice."},
                    "final": {"type": "boolean", "description": "True for the end-of-turn line."},
                    "name": {"type": "string", "description": "Optional new name if your task changed."},
                },
                "required": ["message"],
            },
        },
        {
            "name": "narrator_cold_open",
            "description": (
                "Play the personality's radio-style cold open: music that ducks under your teaser and a "
                "fixed sign-off. Use it instead of a greeting, once, right after narrator_start, when the "
                "session facts say cold_open: available. Returns at once."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "teaser": {"type": "string",
                               "description": "One or two sentences in character previewing the session (under 200 characters)."},
                    "workspace": {"type": "string", "description": "The workspace folder's name, not its path."},
                    "agent": {"type": "string", "description": "Optional: the assistant's name, e.g. 'Claude'."},
                },
                "required": ["teaser"],
            },
        },
        {
            "name": "narrator_set_voice",
            "description": "Switch this session's voice and speak a short sample line in it.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "voice": {"type": "string", "description": "Voice key, display name, or first name."},
                    "message": {"type": "string", "description": "A natural sample line in character."},
                },
                "required": ["voice", "message"],
            },
        },
        {
            "name": "narrator_voices",
            "description": "List an engine's voices (default: the current one), with gender and accent.",
            "inputSchema": {"type": "object", "properties": {
                "engine": {"type": "string", "enum": engines.names(),
                           "description": "Another engine to list without switching to it."}}},
        },
        {
            "name": "narrator_stop",
            "description": "Stop all narration now and clear the speech queue, for every narrator.",
            "inputSchema": {"type": "object", "properties": {}},
        },
    ]


class NarratorError(Exception):
    pass


def setup_steps(problems: list[Problem]) -> str:
    from ks_agent_narrator.setup.source import doctor_hint

    steps = "\n\n".join(f"{i}. {p}" for i, p in enumerate(problems, 1))
    if all(p.retry for p in problems):
        return ("The narrator is getting ready and can't speak yet. Tell the user in one short written "
                f"sentence, keep working, and call narrator_start again when it says.\n\n{steps}")
    return ("The narrator isn't ready, so don't narrate this conversation. Tell the user what's missing "
            "and give them these steps with commands intact. Never ask them to paste an API key into "
            f"the chat.\n\n{steps}\n\n{doctor_hint()}")


class Narrator:
    def __init__(self) -> None:
        self.client_name = "an MCP client"
        self.session: Session | None = None
        self.personality_choice: str | None = None  # kept for the conversation once chosen
        self.engine_choice: str | None = None  # likewise
        self.introduced = False  # the default-engine notice is given once per conversation
        self.speaker = Speaker()

    # ── helpers ──

    def _require(self) -> Session:
        if self.session is None:
            raise NarratorError("The narrator isn't started. Call narrator_start first.")
        return self.session

    def _say(self, text: str, final: bool = False) -> None:
        s = self._require()
        entry = bus.enqueue(s.id, s.name, s.engine.name, final=final)
        self.speaker.submit(Line(entry, text, s.engine, s.voice, s.settings))

    def _with_failures(self, text: str) -> str:
        failures = self.speaker.failures()
        if not failures:
            return text
        from ks_agent_narrator.setup.source import doctor_hint

        listed = "\n".join(f"- {f}" for f in failures)
        return f"{text}\n\nEarlier lines failed in the background:\n{listed}\n\n{doctor_hint()}"

    # ── tools ──

    def start(self, engine: str | None, name: str | None, greeting: str | None,
              personality: str | None = None) -> str:
        env.borrow_login_env()
        previous = self.session
        if personality and personality.strip():
            self.personality_choice = personality.strip()
        if engine and engine.strip():
            self.engine_choice = engine.strip()
        engine = self.engine_choice
        defaulted = False
        if engine is None:
            try:
                defaulted = config.configured_engine() is None
            except config.ConfigError as e:
                raise NarratorError(str(e)) from None
        try:
            session = Session.create(engine, name or (previous.name if previous else None),
                                     session_id=previous.id if previous else None,
                                     personality=self.personality_choice)
        except (SessionError, config.ConfigError) as e:
            raise NarratorError(str(e)) from None
        problems = session.engine.preflight(session.settings, live=True)
        if env.find_player() is None:
            problems.append(Problem(NO_PLAYER))
        if problems:
            self.session = None
            raise NarratorError(setup_steps(problems))
        self.session = session
        spoke = bool(greeting and greeting.strip())
        notice = ""
        if defaulted and not self.introduced:
            self.introduced = True
            found = personalities.find(session.personality)
            has_cold_open = bool(found and found.cold_open_file())
            # With a cold open coming, the model says the line after it instead.
            line = None if has_cold_open and not spoke else engine_choice.spoken_line(session.engine.name)
            if line:
                greeting = f"{greeting.strip()} {line}" if spoke else line
                spoke = True
            notice = "\n\n" + engine_choice.instructions(session.engine.name, line)
        if spoke:
            self._say(greeting.strip())
        return self._with_failures(compose(session, spoke_greeting=spoke) + notice)

    def speak(self, message: str, final: bool, name: str | None) -> str:
        s = self._require()
        if not message.strip():
            raise NarratorError("message is empty.")
        s.rename(name)
        self._say(message.strip(), final=final)
        return self._with_failures("Queued.")

    def set_voice(self, voice: str, message: str) -> str:
        s = self._require()
        try:
            v = s.set_voice(voice)
        except SessionError as e:
            raise NarratorError(str(e)) from None
        if message.strip():
            self._say(message.strip())
        return self._with_failures(
            f"Switched to {v.describe()}. Adjust self-references to the voice's gender and idiom to its accent.")

    def cold_open(self, teaser: str, workspace: str | None, agent: str | None) -> str:
        s = self._require()
        if not teaser.strip():
            raise NarratorError("teaser is empty.")
        found = personalities.find(s.personality)
        path = found.cold_open_file() if found else None
        if path is None:
            raise NarratorError(f"The {s.personality} personality has no cold open. Speak a greeting with "
                                "narrator_speak instead.")
        try:
            spec = cold_open.load(path)
        except cold_open.ColdOpenError as e:
            raise NarratorError(f"{e} Speak a greeting with narrator_speak instead.") from None
        values = {"teaser": teaser.strip(), "workspace": (workspace or "").strip() or "this",
                  "agent": (agent or "").strip() or cold_open.agent_name(self.client_name)}
        entry = bus.enqueue(s.id, s.name, s.engine.name, final=True)
        self.speaker.submit(cold_open.ColdOpen(entry, teaser.strip(), s.engine, s.voice, s.settings, spec, values))
        return self._with_failures("Cold open queued. Don't speak a separate greeting.")

    def voices(self, engine: str | None = None) -> str:
        s = self.session
        if engine and (s is None or engine != s.engine.name):
            try:
                other = engines.get(engine)
            except KeyError:
                raise NarratorError(f"Unknown engine {engine!r}. Choose one of: {', '.join(engines.names())}.") from None
            listed = voices.catalog(other)
            head = f"{other.name} voices (narrator_start with engine={other.name} to use them):"
            current, pool = None, set()
        else:
            s = self._require()
            listed = voices.catalog(s.engine)
            pool = {v.id for v in voice_pool(s.personality, s.engine)}
            current = s.voice.id
            head = f"{s.engine.name} voices (* = current, + = in this personality's random draw):"
        rows = []
        for v in listed:
            mark = "* " if v.id == current else ("+ " if v.id in pool else "  ")
            rows.append(f"{mark}{v.key}: {v.describe()}" + (f" — {v.notes}" if v.notes else ""))
        return self._with_failures(head + "\n" + "\n".join(rows))

    def stop(self) -> str:
        count = bus.stop_all()
        return self._with_failures(f"Stopped. Cleared {count} queued line(s).")

    def call(self, tool: str, a: dict) -> str:
        if tool == "narrator_start":
            return self.start(a.get("engine"), a.get("name"), a.get("greeting"), a.get("personality"))
        if tool == "narrator_speak":
            return self.speak(str(a.get("message", "")), bool(a.get("final")), a.get("name"))
        if tool == "narrator_set_voice":
            return self.set_voice(str(a.get("voice", "")), str(a.get("message", "")))
        if tool == "narrator_cold_open":
            return self.cold_open(str(a.get("teaser", "")), a.get("workspace"), a.get("agent"))
        if tool == "narrator_voices":
            return self.voices(a.get("engine"))
        if tool == "narrator_stop":
            return self.stop()
        raise KeyError(tool)


def handle(narrator: Narrator, msg: dict) -> dict | None:
    method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}

    def ok(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if msg_id is None:  # a notification: no reply
        return None
    if method == "initialize":
        requested = params.get("protocolVersion")
        narrator.client_name = (params.get("clientInfo") or {}).get("name") or narrator.client_name
        return ok({
            "protocolVersion": requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": tools()})
    if method == "tools/call":
        tool, args = params.get("name"), params.get("arguments") or {}
        if not isinstance(args, dict):
            return err(-32602, "arguments must be an object")
        try:
            text, is_error = narrator.call(tool, args), False
        except KeyError:
            return err(-32602, f"Unknown tool: {tool}")
        except NarratorError as e:
            text, is_error = str(e), True
        except Exception as e:  # keep the server alive; tell the model
            env.log(f"{tool} crashed: {e!r}")
            text, is_error = f"{type(e).__name__}: {e}", True
        return ok({"content": [{"type": "text", "text": text}], "isError": is_error})
    return err(-32601, f"Method not found: {method}")


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    narrator = Narrator()
    env.log(f"ready (version {__version__})")
    for raw in stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            reply = handle(narrator, msg) if isinstance(msg, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    # The client closed the connection. Let queued lines (usually the final
    # one) finish rather than cutting them off.
    if not narrator.speaker.drain(DRAIN_ON_EXIT):
        env.log("gave up waiting for queued lines")
    return 0
