"""ks-agent-narrate: the command line, for hooks, scripts and agents without MCP.

    ks-agent-narrate say "Done." --final [--session ID] [--name NAME] [--background]
    ks-agent-narrate stop
    ks-agent-narrate status
    ks-agent-narrate voices [list|add|remove|measure] [--engine E]
    ks-agent-narrate kokoro [download|status|stop]
    ks-agent-narrate setup        # interactive; flags let an agent run it
    ks-agent-narrate doctor       # re-run every check, with a fix for each failure
    ks-agent-narrate uninstall    # undo setup; --dry-run previews it
    ks-agent-narrate mcp          # run the MCP server on stdio

Exit codes mean something: 0 spoken (or queued with --background), 1 the
narrator can't speak (the reason is on stderr), 2 bad usage.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from ks_agent_narrator import __version__, bus, config, env, paths

DEFAULT_CLI_SESSION = "cli"


def _failures_file(session: str):
    safe = "".join(c for c in session if c.isalnum() or c in "-_") or "anonymous"
    return paths.ensure_dir(paths.cache_dir()) / f"failures-{safe}.log"


def _report_background_failures(session: str) -> None:
    path = _failures_file(session)
    try:
        text = path.read_text(encoding="utf-8").strip()
        path.unlink()
    except OSError:
        return
    if text:
        print(f"Warning: earlier background lines failed:\n{text}", file=sys.stderr)


def cmd_say(args: argparse.Namespace) -> int:
    from ks_agent_narrator.engines.base import EngineError, Problem
    from ks_agent_narrator.playback import NO_PLAYER, Line, PlaybackError, spawn_detached, speak_line
    from ks_agent_narrator.session import Session, SessionError

    message = " ".join(args.message).strip() if args.message else ""
    if not message or message == "-":
        message = sys.stdin.read().strip() if not sys.stdin.isatty() else ""
    if not message:
        print("Error: nothing to say. Pass a message or pipe text in.", file=sys.stderr)
        return 2

    env.borrow_login_env()
    session_id = args.session or os.environ.get("KS_AGENT_NARRATOR_SESSION") or DEFAULT_CLI_SESSION
    if not args.entry:
        _report_background_failures(session_id)
    try:
        session = Session.create(args.engine, args.name, session_id=session_id)
        if args.voice:
            session.set_voice(args.voice)
    except (SessionError, config.ConfigError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if not args.entry:
        problems = session.engine.preflight(session.settings, live=False)
        if env.find_player() is None:
            problems.append(Problem(NO_PLAYER))
        if problems:
            from ks_agent_narrator.setup.source import doctor_hint

            print("The narrator can't speak:\n\n" + "\n\n".join(str(p) for p in problems)
                  + f"\n\n{doctor_hint()}", file=sys.stderr)
            return 1

    entry = args.entry or bus.enqueue(session.id, session.name, session.engine.name, final=args.final)
    if args.background:
        child = ["say", "--entry", entry, "--session", session.id, "--engine", session.engine.name,
                 "--voice", session.voice.id, "--", message]
        bus.set_owner(entry, spawn_detached(child))
        return 0

    try:
        speak_line(Line(entry, message, session.engine, session.voice, session.settings))
    except (EngineError, PlaybackError) as e:
        if args.entry:  # a detached child: nobody sees stderr, so keep it for the next call
            with open(_failures_file(session.id), "a", encoding="utf-8") as f:
                f.write(f"- {message[:60]!r}: {e}\n")
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_stop(_: argparse.Namespace) -> int:
    print(f"Stopped. Cleared {bus.stop_all()} queued line(s).")
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    print(json.dumps(bus.status(), indent=2))
    return 0


def _engine(name: str | None):
    from ks_agent_narrator import engines

    name = name or config.load()["engine"]
    try:
        return engines.get(name)
    except KeyError:
        print(f"Error: unknown engine {name!r}. Choose one of: {', '.join(engines.names())}.", file=sys.stderr)
        return None


def cmd_voices(args: argparse.Namespace) -> int:
    from ks_agent_narrator import voices

    env.borrow_login_env()
    try:
        engine = _engine(args.engine)
    except config.ConfigError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if engine is None:
        return 2
    action = args.action or "list"
    if action == "list":
        listed = voices.catalog(engine)
        print(f"{engine.name} voices ({len(listed)}):")
        for v in listed:
            gain = f"{v.gain_db:+.1f} dB" if v.gain_db else ""
            print(f"  {v.key:<20} {v.describe():<44} {gain:>8}  {v.notes or ''}".rstrip())
        print(f"Your own voices: {voices.user_file(engine.name)}")
        return 0
    if action == "add":
        if not args.voice:
            print("Error: give the voice id to add.", file=sys.stderr)
            return 2
        try:
            v = voices.add_user_voice(engine, args.voice, key=args.key, name=args.name,
                                      gender=args.gender, accent=args.accent, notes=args.notes)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        print(f"Added {v.key}: {v.describe()} to {voices.user_file(engine.name)}")
        missing = [f for f in ("gender", "accent") if not getattr(v, f)]
        if missing:
            print(f"Tip: set its {' and '.join(missing)} with --{' --'.join(missing)}, so personalities "
                  "can match it (remove and add it again).")
        if not args.no_measure:
            return _measure(engine, [v], args, show_all=False)
        return 0
    if action == "remove":
        if not args.voice:
            print("Error: give the voice to remove.", file=sys.stderr)
            return 2
        try:
            v = voices.remove_user_voice(engine.name, args.voice)
        except (ValueError, OSError) as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        print(f"Removed {v.key}.")
        return 0
    # measure
    every = voices.catalog(engine)
    if args.voice:
        from ks_agent_narrator.engines.base import find_voice

        v = find_voice(args.voice, every)
        if v is None:
            print(f"Error: unknown voice {args.voice!r}.", file=sys.stderr)
            return 1
        chosen = [v]
    else:
        chosen = [v for v in every if args.remeasure or v.loudness is None]
        if not args.builtin:
            chosen = [v for v in chosen if v.source == "user"]
    return _measure(engine, chosen, args)


def _measure(engine, chosen, args: argparse.Namespace, show_all: bool = True) -> int:
    from ks_agent_narrator import voices

    if not chosen:
        print("Nothing to measure: every voice already has a loudness (pass --remeasure to redo them).")
        return 0
    settings = config.engine_settings(config.load(), engine.name, engine.settings_schema())
    problems = engine.preflight(settings, live=True)
    if problems:
        print("The engine can't speak:\n\n" + "\n\n".join(str(p) for p in problems), file=sys.stderr)
        return 1
    print(f"Measuring {len(chosen)} voice(s) on {engine.name}...")
    try:
        failures = voices.measure(engine, settings, chosen, target=args.target, dry_run=args.dry_run,
                                  write_builtin=args.builtin, show_all=show_all)
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 1 if failures else 0


def cmd_kokoro(args: argparse.Namespace) -> int:
    from ks_agent_narrator.engines.kokoro import engine as kokoro, models

    action = args.action or "status"
    if action == "download":
        if models.ready():
            print(f"Kokoro's model is ready in {models.model_dir()}.")
            return 0
        print(f"Downloading Kokoro's voice model into {models.model_dir()} (about 350 MB)...")
        last = [""]

        def report(p: str) -> None:
            if p != last[0]:
                print(f"  {p}", flush=True)
                last[0] = p

        try:
            models.download_blocking(report, interval=5.0)
        except RuntimeError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        print("Done.")
        return 0
    if action == "stop":
        print("Stopped Kokoro's daemon." if kokoro.stop_daemon() else "Kokoro's daemon isn't running.")
        return 0
    info = kokoro.ping()
    print(f"model: {'ready' if models.ready() else 'not downloaded (' + models.progress() + ')'} in {models.model_dir()}")
    print(f"daemon: {'running, pid ' + str(info.get('pid')) + ', version ' + str(info.get('version')) if info else 'not running'}")
    print(f"socket: {kokoro.socket_path()}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """One engine's readiness, as setup and doctor see it through a client's
    own command: quick checks first, then a real request."""
    from ks_agent_narrator import engines
    from ks_agent_narrator.engines.base import Problem

    env.borrow_login_env()
    player = env.find_player()
    out: dict = {"engine": args.engine, "player": player[0] if player else None, "problems": []}
    try:
        engine = engines.get(args.engine)
        settings = config.engine_settings(config.load(), engine.name, engine.settings_schema())
        problems = engine.preflight(settings, live=False) or engine.preflight(settings, live=True)
    except KeyError:
        problems = [Problem(f"Unknown engine {args.engine!r}.", f"Choose one of: {', '.join(engines.names())}.")]
    except config.ConfigError as e:
        problems = [Problem(str(e))]
    except Exception as e:  # a broken install must still answer in JSON
        problems = [Problem(f"The {args.engine} engine failed to load: {type(e).__name__}: {e}")]
    out["problems"] = [{"summary": p.summary, "fix": p.fix, "retry": p.retry} for p in problems]
    out["ok"] = not problems
    if args.json:
        print(json.dumps(out))
    else:
        print(f"{args.engine}: " + ("ready" if not problems else "\n\n".join(str(p) for p in problems)))
        print(f"player: {out['player'] or 'none found'}")
    return 0 if not problems else 1


def cmd_setup(args: argparse.Namespace) -> int:
    from ks_agent_narrator.setup import wizard

    return wizard.run(args)


def run_uninstall(argv: list[str]) -> int:
    """Runs the uninstall script that ships in the trigger skill, so the
    command and the skill always remove things the same way. The script
    parses its own flags (see `ks-agent-narrate uninstall --help`)."""
    import importlib.util

    script = paths.data_dir() / "skill" / "ks-agent-narrator" / "scripts" / "uninstall.py"
    spec = importlib.util.spec_from_file_location("ks_agent_narrator_uninstall", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main(argv)


def cmd_doctor(args: argparse.Namespace) -> int:
    from ks_agent_narrator.setup import checks

    return checks.doctor(as_json=args.json)


def cmd_mcp(_: argparse.Namespace) -> int:
    from ks_agent_narrator.mcp_server import serve

    return serve()


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ks-agent-narrate", description="Narrate aloud with ks-agent-narrator.")
    p.add_argument("--version", action="version", version=f"ks-agent-narrator {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    say = sub.add_parser("say", help="Speak a line")
    say.add_argument("message", nargs="*", help="Text to speak, or - to read stdin")
    say.add_argument("--final", action="store_true", help="End-of-turn line: never dropped for waiting too long")
    say.add_argument("--session", help="Session id (default: $KS_AGENT_NARRATOR_SESSION or 'cli'); keeps the voice and name")
    say.add_argument("--name", help="How this narrator is introduced, e.g. 'the docs agent'")
    say.add_argument("--engine", help="TTS engine (default: from config.yaml)")
    say.add_argument("--voice", help="Voice key, name or id for this session")
    say.add_argument("--background", "-b", action="store_true", help="Return at once; play in a detached process")
    say.add_argument("--entry", help=argparse.SUPPRESS)  # internal: the queue entry a detached child plays
    say.set_defaults(func=cmd_say)

    sub.add_parser("stop", help="Stop all narration and clear the queue").set_defaults(func=cmd_stop)
    sub.add_parser("status", help="Show the queue and active narrators").set_defaults(func=cmd_status)
    voices = sub.add_parser("voices", help="List, add, remove or measure voices")
    voices.add_argument("action", nargs="?", choices=["list", "add", "remove", "measure"], default="list")
    voices.add_argument("voice", nargs="?", help="Voice id (add), or key or name (remove, measure)")
    voices.add_argument("--engine", help="Engine (default: from config.yaml)")
    voices.add_argument("--key", help="add: the short name to ask for it by")
    voices.add_argument("--name", help="add: display name")
    voices.add_argument("--gender", choices=["male", "female", "non-binary"], help="add: the voice's gender")
    voices.add_argument("--accent", help="add: lowercase accent, e.g. british")
    voices.add_argument("--notes", help="add: one line on what it's good at")
    voices.add_argument("--no-measure", action="store_true", help="add: skip measuring its loudness")
    voices.add_argument("--remeasure", action="store_true", help="measure: redo voices already measured")
    voices.add_argument("--builtin", action="store_true",
                        help="measure: include built-in voices and write the shipped catalog (maintainers)")
    voices.add_argument("--target", type=float, help="measure: target LUFS (default: the built-in median)")
    voices.add_argument("--dry-run", action="store_true", help="measure: print results without writing")
    voices.set_defaults(func=cmd_voices)

    kokoro = sub.add_parser("kokoro", help="Kokoro's model download and warm daemon")
    kokoro.add_argument("action", nargs="?", choices=["download", "status", "stop"], default="status")
    kokoro.set_defaults(func=cmd_kokoro)

    setup = sub.add_parser("setup", help="Set up the narrator for your apps (interactive, or with flags)")
    setup.add_argument("--clients", help="Apps to set up: comma-separated keys (claude-code, claude-desktop, "
                       "claude-desktop-3p, kiro, codex, cursor, quick), 'detected' or 'none'")
    setup.add_argument("--engines", help="Engines to install: comma-separated (kokoro, polly, elevenlabs)")
    setup.add_argument("--default-engine", help="The engine new conversations use (default: the first)")
    setup.add_argument("--polly-profile", help="AWS profile for Polly")
    setup.add_argument("--polly-region", help="AWS region for Polly")
    setup.add_argument("--elevenlabs-key", choices=["prompt", "env", "keep", "skip"],
                       help="prompt: type it (hidden); env: store $ELEVENLABS_API_KEY; keep: use what's set; skip")
    setup.add_argument("--store", choices=["keychain", "file"],
                       help="Where to keep the key (default: the Keychain on macOS, else the credentials file)")
    setup.add_argument("--install-mpv", action=argparse.BooleanOptionalAction, default=None,
                       help="Install mpv with Homebrew if no player is found")
    setup.add_argument("--source", help="Package source the apps install from, e.g. git+https://...@main "
                       "(default: where this copy came from)")
    setup.add_argument("--uvx", help="Path to uvx (default: found automatically)")
    setup.add_argument("--command", help=argparse.SUPPRESS)  # development: a server command instead of uvx
    setup.add_argument("--no-skill", action="store_true", help="Don't install the ks-agent-narrator trigger skill")
    setup.add_argument("--no-speak", action="store_true", help="Skip the spoken test")
    setup.add_argument("--yes", "-y", action="store_true", help="Never prompt; use flags and defaults")
    setup.add_argument("--dry-run", action="store_true", help="Show what would change, change nothing")
    setup.set_defaults(func=cmd_setup)

    # Listed for --help only: main() hands `uninstall` and its flags to the script.
    sub.add_parser("uninstall", help="Remove the narrator from your apps and this computer (--dry-run previews it)")

    doctor = sub.add_parser("doctor", help="Check everything and explain how to fix each problem")
    doctor.add_argument("--json", action="store_true", help="Machine-readable output")
    doctor.set_defaults(func=cmd_doctor)

    check = sub.add_parser("check")  # internal: one engine's readiness, for setup and doctor
    check.add_argument("--engine", required=True)
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_check)

    sub.add_parser("mcp", help="Run the MCP server on stdio").set_defaults(func=cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["uninstall"]:
        try:
            return run_uninstall(argv[1:])
        except KeyboardInterrupt:
            return 130
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
