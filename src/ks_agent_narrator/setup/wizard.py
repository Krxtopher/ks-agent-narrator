"""`ks-agent-narrate setup`: one command from nothing to a spoken "you're set".

Interactive in a terminal. With --yes, or when stdin isn't a terminal (an
agent running it), it never prompts: flags and sensible defaults decide, and
anything that needs the user's own hands (typing an API key) is printed as
one command for them to run.
"""

from __future__ import annotations

import argparse
import configparser
import getpass
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from ks_agent_narrator import config, credentials, env, paths
from ks_agent_narrator.setup import checks as ck
from ks_agent_narrator.setup import clients as cl
from ks_agent_narrator.setup.source import ServerCommand, cli_hint, find_uvx, installed_source, uvx_command

ENGINES = ["kokoro", "polly", "elevenlabs"]
ENGINE_NOTES = {
    "kokoro": "offline, no account; downloads a 350 MB voice model once",
    "polly": "Amazon Polly with your AWS credentials",
    "elevenlabs": "the most expressive voices; needs an ElevenLabs API key",
}
KEY_NAME = "ELEVENLABS_API_KEY"
KEY_URL = "https://elevenlabs.io/app/settings/api-keys"
CONFIRMATION = "If you can hear this, you're set."
REMOVE = object()  # update_config: delete this key


class UI:
    def __init__(self, interactive: bool):
        self.interactive = interactive

    def say(self, text: str = "") -> None:
        print(text, flush=True)

    def step(self, n: int, title: str) -> None:
        print(f"\n{n}. {title}", flush=True)

    def _input(self, prompt: str) -> str:
        try:
            return input(prompt).strip()
        except EOFError:
            return ""

    def yes(self, question: str, default: bool) -> bool:
        if not self.interactive:
            return default
        hint = "[Y/n]" if default else "[y/N]"
        while True:
            a = self._input(f"   {question} {hint} ").lower()
            if not a:
                return default
            if a in ("y", "yes"):
                return True
            if a in ("n", "no"):
                return False

    def text(self, question: str, default: str | None) -> str | None:
        if not self.interactive:
            return default
        a = self._input(f"   {question}{f' [{default}]' if default else ''}: ")
        return a or default

    def many(self, question: str, options: list[tuple[str, str]], defaults: list[str]) -> list[str]:
        if not self.interactive:
            return list(defaults)
        print(f"   {question}")
        for i, (key, label) in enumerate(options, 1):
            print(f"     {i}. [{'x' if key in defaults else ' '}] {label}")
        while True:
            a = self._input("   Numbers separated by commas, or Return for the ticked ones: ")
            if not a:
                return list(defaults)
            try:
                picked = [options[int(x) - 1][0] for x in a.replace(" ", ",").split(",") if x]
            except (ValueError, IndexError):
                print("   Please type numbers from the list.")
                continue
            if picked:
                return list(dict.fromkeys(picked))

    def one(self, question: str, options: list[tuple[str, str]], default: str) -> str:
        if not self.interactive or len(options) < 2:
            return default
        print(f"   {question}")
        for i, (key, label) in enumerate(options, 1):
            print(f"     {i}. {label}{'  (default)' if key == default else ''}")
        while True:
            a = self._input("   Number, or Return for the default: ")
            if not a:
                return default
            try:
                return options[int(a) - 1][0]
            except (ValueError, IndexError):
                print("   Please type a number from the list.")

    def secret(self, prompt: str) -> str:
        try:
            return getpass.getpass(f"   {prompt}: ").strip()
        except (EOFError, KeyboardInterrupt):
            return ""


def _csv(value: str | None) -> list[str] | None:
    return [x.strip() for x in value.split(",") if x.strip()] if value else None


# ─── AWS profiles ───────────────────────────────────────────────────────────


def aws_profiles() -> dict[str, str | None]:
    """{profile: its region or None} from ~/.aws/config and ~/.aws/credentials."""
    h = cl.home()
    out: dict[str, str | None] = {}
    for path, prefixed in ((Path(os.environ.get("AWS_CONFIG_FILE") or h / ".aws" / "config"), True),
                           (Path(os.environ.get("AWS_SHARED_CREDENTIALS_FILE") or h / ".aws" / "credentials"), False)):
        parser = configparser.RawConfigParser()
        try:
            parser.read(path, encoding="utf-8")
        except (configparser.Error, OSError, UnicodeDecodeError):
            continue
        for section in parser.sections():
            name = section
            if prefixed:
                if section.startswith("profile "):
                    name = section[len("profile "):].strip()
                elif section != "default":
                    continue  # sso-session and services sections
            out.setdefault(name, parser.get(section, "region", fallback=None))
    return out


# ─── config.yaml ────────────────────────────────────────────────────────────


def update_config(changes: dict[str, Any], ui: UI, dry_run: bool) -> None:
    """Apply {"engine": ..., "polly": {...}} to config.yaml, backing it up first."""
    path = config.config_file()
    data: dict[str, Any] = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise config.ConfigError(f"{path} must be a mapping of settings.")
    new = dict(data)
    for key, value in changes.items():
        if isinstance(value, dict):
            section = dict(new.get(key) or {})
            for k, v in value.items():
                if v is None:
                    section.pop(k, None)
                else:
                    section[k] = v
            if section:
                new[key] = section
            else:
                new.pop(key, None)
        elif value is REMOVE:
            new.pop(key, None)
        elif value is not None:
            new[key] = value
    if new == data:
        ui.say(f"   Settings unchanged: {path}")
        return
    if dry_run:
        ui.say(f"   Would update {path}: " + str({k: ("(removed)" if v is REMOVE else v) for k, v in changes.items()}))
        return
    saved = cl.backup(path)
    paths.ensure_dir(path.parent)
    cl.write_atomic(path, yaml.safe_dump(new, sort_keys=False, allow_unicode=True))
    ui.say(f"   Saved settings to {path}" + (f" (backup: {saved.name})" if saved else ""))


# ─── Steps ──────────────────────────────────────────────────────────────────


def ensure_player(ui: UI, args: argparse.Namespace) -> bool:
    env.borrow_login_env()
    found = env.find_player()
    if found:
        ui.say(f"   Audio player: {found[0]}")
        return True
    brew = shutil.which("brew")
    if sys.platform == "darwin" and brew:
        install = args.install_mpv if args.install_mpv is not None else ui.yes(
            "No audio player found. Install mpv with Homebrew now?", default=False)
        if install and not args.dry_run:
            ui.say("   Running `brew install mpv`...")
            r = subprocess.run([brew, "install", "mpv"])
            if r.returncode == 0 and env.find_player():
                ui.say("   Installed mpv.")
                return True
            ui.say("   Homebrew couldn't install mpv.")
        elif install:
            ui.say("   Would run `brew install mpv`.")
            return True
    ui.say(f"   No audio player (mpv or ffplay) was found. {ck.player_fix()}")
    return False


def ensure_elevenlabs_key(ui: UI, args: argparse.Namespace) -> bool:
    env.borrow_login_env()
    mode = args.elevenlabs_key or ("prompt" if ui.interactive else "keep")
    where = args.store or credentials.default_store()
    have = credentials.source(KEY_NAME)
    if mode == "skip":
        ui.say("   Skipped the ElevenLabs key.")
        return have is not None
    if mode == "env":
        value = os.environ.get(KEY_NAME, "").strip()
        if not value:
            ui.say(f"   {KEY_NAME} isn't set in this terminal or your shell profile.")
            return have is not None
        return _store_key(ui, value, where, args.dry_run)
    if have and (mode == "keep" or ui.yes(f"An ElevenLabs key is already set (in the {have}). Keep it?", True)):
        ui.say(f"   Using the ElevenLabs key from the {have}.")
        return True
    if not ui.interactive:
        ui.say("   No ElevenLabs API key yet. Typing it needs your own hands, so run this in a terminal:\n"
               f"     {cli_hint('setup', '--engines', ','.join(args.engines_chosen), '--clients', 'none')}\n"
               "   Never paste the key into a chat.")
        return False
    ui.say(f"   Create a key at {KEY_URL} (it needs Text to Speech access).")
    value = ui.secret("ElevenLabs API key (input is hidden)")
    if not value:
        ui.say("   No key entered; skipping. Run setup again when you have one.")
        return False
    return _store_key(ui, value, where, args.dry_run)


def _store_key(ui: UI, value: str, where: str, dry_run: bool) -> bool:
    if dry_run:
        ui.say(f"   Would store the key in the {where}.")
        return True
    try:
        place = credentials.store(KEY_NAME, value, where)
    except (ValueError, RuntimeError) as e:
        ui.say(f"   {e}")
        return False
    ui.say(f"   Stored the ElevenLabs key in {place}.")
    return True


def choose_polly(ui: UI, args: argparse.Namespace) -> dict[str, Any]:
    current = (config.load().get("polly") or {}) if config.config_file().exists() else {}
    profiles = aws_profiles()
    default = args.polly_profile or current.get("profile") or os.environ.get("AWS_PROFILE") or (
        "default" if "default" in profiles else None)
    if profiles and ui.interactive and not args.polly_profile:
        options = [(p, f"{p}{f'  ({r})' if r else ''}") for p, r in profiles.items()]
        if default not in profiles:
            options.insert(0, ("", "the default credential chain (no profile)"))
            default = ""
        default = ui.one("Which AWS profile should Polly use?", options, default)
    elif not profiles and not args.polly_profile:
        ui.say("   No AWS profiles found in ~/.aws/config; Polly will use the default credential chain.")
    profile = default or None
    region = args.polly_region or current.get("region") or (profiles.get(profile) if profile else None)
    if ui.interactive and not args.polly_region:
        region = ui.text("Polly region (needs the generative engine)", region or "us-east-1")
    ui.say(f"   Polly: profile {profile or '(default chain)'}, region {region or 'us-east-1'}")
    return {"profile": profile, "region": region}


def prepare_engine(ui: UI, command: ServerCommand, engine: str, dry_run: bool) -> list[ck.Check]:
    if dry_run:
        ui.say(f"   Would check {engine} with: {command.display('check', '--engine', engine)}")
        return []
    if engine == "kokoro":
        ui.say("   Fetching Kokoro's voice model if needed (about 350 MB, once)...")
        r = ck.run(command, "kokoro", "download", capture=False)
        if r.returncode != 0:
            return [ck.Check("Engine: kokoro", "fail", "Downloading Kokoro's voice model failed.",
                             f"Check the network connection, then run `{cli_hint('kokoro', 'download')}`.")]
    ui.say(f"   Checking {engine} the way your apps will run it (the first time installs packages)...")
    return ck.check_engines(command, [engine])[1:]  # the player was checked already


# ─── The whole flow ─────────────────────────────────────────────────────────


def run(args: argparse.Namespace) -> int:
    ui = UI(interactive=sys.stdin.isatty() and not args.yes)
    ui.say("Agent Narrator setup" + ("  (dry run: nothing will change)" if args.dry_run else ""))
    problems: list[ck.Check] = []

    # 1. Where it comes from, and how apps will start it.
    ui.step(1, "Package")
    source = args.source or installed_source()
    uvx = None
    if not args.command:
        uvx = args.uvx or find_uvx()
        if not uvx:
            ui.say("   uv isn't installed. Install it (`brew install uv`, or see https://docs.astral.sh/uv/), "
                   "then run setup again.")
            return 1
        if not source:
            source = ui.text("Where should apps install ks-agent-narrator from? (a git URL, e.g. "
                             "git+https://github.com/Krxtopher/ks-agent-narrator)", None)
        if not source:
            ui.say("   Couldn't tell where this copy was installed from. Pass --source, e.g. "
                   "--source 'git+https://github.com/Krxtopher/ks-agent-narrator@main'.")
            return 1
        ui.say(f"   Source: {source}\n   uvx: {uvx}")

    # 2. Apps.
    ui.step(2, "Apps")
    detected = [c.key for c in cl.CLIENTS if c.detected()]
    if args.clients:
        wanted = [] if args.clients == "none" else detected if args.clients == "detected" else _csv(args.clients)
    else:
        options = [(c.key, f"{c.label}{'' if c.key in detected else '  (not found)'}") for c in cl.CLIENTS]
        wanted = ui.many("Which apps should get the narrator?", options, detected)
    try:
        chosen = [cl.by_key(k) for k in wanted]
    except KeyError as e:
        ui.say(f"   Unknown app {e.args[0]!r}. Choose from: {', '.join(c.key for c in cl.CLIENTS)}.")
        return 2
    ui.say("   " + (", ".join(c.label for c in chosen) if chosen else "none"))

    # 3. Engines.
    ui.step(3, "Voices")
    engines = _csv(args.engines) or ui.many("Which voice engines do you want?",
                                            [(e, f"{e}: {ENGINE_NOTES[e]}") for e in ENGINES], ["kokoro"])
    unknown = [e for e in engines if e not in ENGINES and not args.command]
    if unknown:
        ui.say(f"   Unknown engine {unknown[0]!r}. Choose from: {', '.join(ENGINES)}.")
        return 2
    default_engine = args.default_engine or ui.one(
        "Which engine should new conversations use?", [(e, e) for e in engines], engines[0])
    if default_engine not in engines:
        engines.append(default_engine)
    args.engines_chosen = engines
    ui.say(f"   Engines: {', '.join(engines)} (default: {default_engine})")
    if args.command:
        command = ServerCommand(shlex.split(args.command))
    else:
        command = uvx_command(uvx, source, [e for e in engines if e in ENGINES])
    ui.say(f"   Apps will run: {command.display('mcp')}")

    # 4. Audio player.
    ui.step(4, "Audio player")
    if not ensure_player(ui, args):
        problems.append(ck.Check("Audio player", "fail", "No audio player.", ck.player_fix()))

    # 5. Credentials and engine settings.
    ui.step(5, "Accounts")
    # Only pin the engine when the user picked one. Left unset, conversations
    # start on Kokoro and the narrator offers the other engines.
    explicit = bool(args.default_engine) or (ui.interactive and len(engines) > 1)
    changes: dict[str, Any] = {"engine": default_engine}
    if not explicit and default_engine == config.DEFAULT_ENGINE:
        try:
            pinned = config.configured_engine()
        except config.ConfigError:
            pinned = None
        changes["engine"] = REMOVE if pinned and pinned not in engines else None
    if "elevenlabs" in engines:
        ensure_elevenlabs_key(ui, args)  # step 6's check reports a missing or rejected key
    if "polly" in engines:
        changes["polly"] = choose_polly(ui, args)
    if not ({"elevenlabs", "polly"} & set(engines)):
        ui.say("   Nothing needed.")
    try:
        update_config(changes, ui, args.dry_run)
    except (config.ConfigError, yaml.YAMLError, OSError) as e:
        ui.say(f"   Couldn't update the settings: {e}")
        return 1

    # 6. Check each engine through the apps' own command.
    ui.step(6, "Checking the engines")
    engine_problems: list[ck.Check] = []
    for engine in engines:
        found = prepare_engine(ui, command, engine, args.dry_run)
        engine_problems += [c for c in found if c.status != "ok"]
        ck.print_checks(found)
    problems += engine_problems

    # 7. Register the server, and 8. the trigger skill.
    ui.step(7, "Adding the narrator to your apps")
    doctor = cli_hint("doctor")
    restarts: list[str] = []
    for client in chosen:
        try:
            change = cl.register(client, command, dry_run=args.dry_run)
        except (cl.ConfigFileError, OSError) as e:
            ui.say(f"   ✗ {client.label}: {e}")
            problems.append(ck.Check(client.label, "fail", str(e)))
            continue
        if client.kind == "manual":
            ui.say(f"   {client.label}: add this server in Quick's MCP settings (paste the block below). Keep any "
                   "keys out of it: store them in Quick's Configure secrets instead.\n")
            ui.say("\n".join("     " + line for line in change.message.splitlines()))
            continue
        note = f" (backup: {change.backup.name})" if change.backup else ""
        ui.say(f"   ✓ {client.label}: {change.message} in {change.path}{note}")
        if change.changed:
            restarts.append(f"{client.label}: {client.restart}")
        if not args.no_skill:
            result = cl.install_skill(client, doctor, dry_run=args.dry_run)
            if result in ("installed", "updated"):
                ui.say(f"     {'Would install' if args.dry_run else result.capitalize()} the ks-agent-narrator "
                       f"skill in {client.skill_dir()}")
            elif result == "foreign":
                ui.say(f"     Left {client.skill_dir()} alone: it holds a ks-agent-narrator skill setup didn't write.")

    if not args.dry_run:
        ck.save_state({"source": source, "command": command.to_json(), "engines": engines,
                       "default_engine": default_engine, "clients": [c.key for c in chosen]})

    # 9. Say it out loud.
    ui.step(8, "Testing the voice")
    if args.dry_run or args.no_speak:
        ui.say("   Skipped.")
    elif problems:
        ui.say("   Skipped until the problems below are fixed.")
    else:
        r = ck.run(command, "say", "--final", "--session", "setup", "--engine", default_engine, CONFIRMATION,
                   timeout=120)
        if r.returncode != 0:
            detail = (r.stderr or "").strip().splitlines()
            problems.append(ck.Check("Speech test", "fail", detail[-1] if detail else f"exit {r.returncode}",
                                     f"Run `{doctor}`."))
        else:
            ui.say(f"   Said: \"{CONFIRMATION}\"")
            if ui.interactive and not ui.yes("Did you hear it?", default=True):
                ui.say("   Check the volume and the output device (System Settings > Sound), then try "
                       f"`{cli_hint('say', 'Testing.')}`.")

    ui.say("")
    if problems:
        ui.say("Not quite done. Fix these, then run setup again:")
        ck.print_checks(problems)
        return 1
    if restarts:
        ui.say("Done. To start using it:")
        for r in restarts:
            ui.say(f"  - {r}")
        ui.say('Then ask the agent to "narrate".')
    else:
        ui.say('Done. Ask an agent to "narrate".')
    return 0
