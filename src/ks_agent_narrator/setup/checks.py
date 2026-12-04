"""The checks behind `ks-agent-narrate doctor`, also used at the end of setup.

Engine checks don't run in this process: they run the very command a client
starts (uvx with the chosen extras) under the bare environment desktop apps
give MCP servers, so "doctor passes" means "the clients will work".
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ks_agent_narrator import __version__, config, credentials, env, paths
from ks_agent_narrator.setup import clients as cl
from ks_agent_narrator.setup.source import ServerCommand, cli_hint, find_uvx, installed_source, uvx_command

BARE_PATH = "/usr/bin:/bin"
PREPARE_TIMEOUT = 900  # the first uvx run may download large dependencies (Kokoro's onnxruntime)


@dataclass
class Check:
    name: str
    status: str  # "ok" | "warn" | "fail"
    detail: str = ""
    fix: str = ""


# ─── Setup state (what setup chose, so doctor checks the same things) ───────


def state_file() -> Path:
    return paths.config_dir() / "setup.json"


def load_state() -> dict[str, Any]:
    try:
        data = json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict[str, Any]) -> None:
    paths.ensure_dir(state_file().parent)
    cl.write_atomic(state_file(), json.dumps({**state, "version": __version__,
                                               "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=2) + "\n")


# ─── Running the client's command in a bare environment ─────────────────────


def bare_env(command: ServerCommand) -> dict[str, str]:
    """What a desktop app gives an MCP server: a bare PATH, HOME and the user,
    plus the entry's own "env". ks-agent-narrator's own variables pass through, as
    the server would borrow them from the login shell anyway."""
    out = {"PATH": BARE_PATH}
    for key in ("HOME", "USER", "LOGNAME", "TMPDIR", "SHELL", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA",
                "USERPROFILE"):
        if os.environ.get(key):
            out[key] = os.environ[key]
    passthrough = [k for k in os.environ.get("KS_AGENT_NARRATOR_SETUP_PASS_ENV", "").split(",") if k]
    for key, value in os.environ.items():
        if key.startswith("KS_AGENT_NARRATOR_") or key in passthrough:
            out[key] = value
    out.update(command.env)
    return out


def run(command: ServerCommand, *args: str, capture: bool = True, timeout: float = PREPARE_TIMEOUT,
        stdin: str | None = None) -> subprocess.CompletedProcess:
    argv = command.run_args(*args)
    try:
        return subprocess.run(argv, env=bare_env(command), capture_output=capture, text=True,
                              timeout=timeout, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL)
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]} wasn't found.")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"timed out after {int(timeout)} s")


def engine_check(command: ServerCommand, engine: str) -> dict[str, Any]:
    """Run `ks-agent-narrator check` through the client's command. Returns
    {"ok", "problems": [{summary, fix, retry}], "player", "error"}."""
    r = run(command, "check", "--engine", engine, "--json")
    try:
        data = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        tail = "\n".join((r.stderr or "").strip().splitlines()[-6:])
        return {"ok": False, "problems": [], "player": None,
                "error": f"The server command failed (exit {r.returncode}).{chr(10) + tail if tail else ''}"}
    data.setdefault("error", None)
    return data


# ─── Individual checks ──────────────────────────────────────────────────────


def player_fix() -> str:
    if sys.platform == "darwin":
        return "Install mpv: `brew install mpv` (get Homebrew at https://brew.sh)."
    if os.name == "nt":
        return "Install mpv: `winget install mpv` (or ffmpeg, which includes ffplay), then restart the app."
    return "Install mpv with your package manager, e.g. `sudo apt install mpv`."


def resolve_command(state: dict[str, Any]) -> tuple[ServerCommand | None, list[Check]]:
    out: list[Check] = []
    saved = ServerCommand.from_json(state.get("command") or {})
    if saved:
        exe = saved.base[0]
        if not (Path(exe).exists() or shutil.which(exe)):
            out.append(Check("Server command", "fail", f"{exe} doesn't exist any more.",
                             f"Install uv (`brew install uv`), then run `{cli_hint('setup')}` again."))
        else:
            out.append(Check("Server command", "ok", saved.display("mcp")))
        return saved, out
    source = installed_source()
    uvx = find_uvx()
    if not uvx:
        out.append(Check("uv", "fail", "uvx wasn't found.",
                         "Install uv: `brew install uv` (or see https://docs.astral.sh/uv/), then run setup."))
        return None, out
    engines = [config.load().get("engine") or config.DEFAULT_ENGINE] if config.config_file().exists() else []
    cmd = uvx_command(uvx, source, engines)
    out.append(Check("Setup", "warn", "Setup hasn't been run, so doctor checks the default command.",
                     f"Run `{cli_hint('setup')}`."))
    return cmd, out


def check_config() -> list[Check]:
    try:
        data = config.load()
    except config.ConfigError as e:
        return [Check("Settings", "fail", str(e), f"Fix the file, or move it away and run `{cli_hint('setup')}`.")]
    from ks_agent_narrator import engines

    if data["engine"] not in engines.names():
        return [Check("Settings", "fail", f"Unknown engine {data['engine']!r} in {config.config_file()}.",
                      f"Set `engine:` to one of {', '.join(engines.names())}.")]
    return [Check("Settings", "ok", f"{config.config_file()} (engine: {data['engine']})")]


def check_engines(command: ServerCommand, engines: list[str]) -> list[Check]:
    out: list[Check] = []
    player_seen: str | None | bool = False
    for engine in engines:
        result = engine_check(command, engine)
        if result.get("error"):
            out.append(Check(f"Engine: {engine}", "fail", result["error"],
                             "Check the network connection and that the package source still exists, then run "
                             f"`{cli_hint('setup')}` again."))
            continue
        if player_seen is False:
            player_seen = result.get("player")
        problems = result.get("problems") or []
        if not problems:
            out.append(Check(f"Engine: {engine}", "ok", result.get("detail") or "ready"))
        for p in problems:
            out.append(Check(f"Engine: {engine}", "warn" if p.get("retry") else "fail", p.get("summary", ""),
                             p.get("fix", "")))
    if player_seen is False:  # no engine ran: look in this process
        env.borrow_login_env()
        found = env.find_player()
        player_seen = found[0] if found else None
    if player_seen:
        out.insert(0, Check("Audio player", "ok", str(player_seen)))
    else:
        out.insert(0, Check("Audio player", "fail", "Neither mpv nor ffplay was found, so nothing can be heard.",
                            player_fix()))
    return out


def check_credentials() -> list[Check]:
    ok = credentials.file_mode_ok()
    if ok is False:
        path = credentials.credentials_file()
        return [Check("Credentials file", "fail", f"{path} can be read by other users.", f"Run `chmod 600 '{path}'`.")]
    return []


def check_clients(state: dict[str, Any], command: ServerCommand | None, doctor: str) -> list[Check]:
    out: list[Check] = []
    chosen = state.get("clients")
    for client in cl.CLIENTS:
        wanted = client.key in chosen if isinstance(chosen, list) else None
        if client.kind == "manual":
            if wanted:
                out.append(Check(client.label, "ok", "Added by hand; doctor can't see Quick's settings."))
            continue
        try:
            entry = cl.current_entry(client)
        except cl.ConfigFileError as e:
            out.append(Check(client.label, "fail", str(e), "Fix the file (setup kept backups next to it)."))
            continue
        if entry is None:
            if wanted:
                out.append(Check(client.label, "fail", f"ks-agent-narrator isn't in {client.config_path()}.",
                                 f"Run `{cli_hint('setup', '--clients', client.key)}`."))
            continue
        exe = str(entry.get("command") or "")
        if exe and not (Path(exe).exists() or shutil.which(exe)):
            out.append(Check(client.label, "fail", f"Its command {exe!r} doesn't exist.",
                             f"Run `{cli_hint('setup', '--clients', client.key)}`."))
        elif command and not cl.entry_matches(entry, command):
            out.append(Check(client.label, "warn",
                             f"It runs a different ks-agent-narrator: {' '.join([exe, *map(str, entry.get('args') or [])])}",
                             f"Run `{cli_hint('setup', '--clients', client.key)}` to point it at this one."))
        else:
            out.append(Check(client.label, "ok", f"registered in {client.config_path()}"))
        skill = cl.skill_state(client, doctor)
        if skill in ("missing", "outdated"):
            out.append(Check(f"{client.label} skill", "fail" if skill == "missing" else "warn",
                             f"The ks-agent-narrator trigger skill is {skill} in {client.skill_dir()}.",
                             f"Run `{cli_hint('setup', '--clients', client.key)}`."))
        elif skill == "foreign":
            out.append(Check(f"{client.label} skill", "warn",
                             f"{client.skill_dir()} holds a ks-agent-narrator skill that setup didn't write.",
                             "Keep it if you wrote it on purpose; otherwise delete the folder and run setup."))
    return out


def doctor_command() -> str:
    return cli_hint("doctor")


def run_checks() -> list[Check]:
    state = load_state()
    checks: list[Check] = [Check("ks-agent-narrator", "ok", f"version {__version__}"
                                 + (f" from {installed_source()}" if installed_source() else ""))]
    command, found = resolve_command(state)
    checks += found
    checks += check_config()
    if command:
        try:
            engines = state.get("engines") or [config.load()["engine"]]
        except config.ConfigError:
            engines = state.get("engines") or []
        checks += check_engines(command, [e for e in engines if e])
    checks += check_credentials()
    checks += check_clients(state, command, doctor_command())
    return checks


MARK = {"ok": "✓", "warn": "!", "fail": "✗"}


def print_checks(checks: list[Check], stream=sys.stdout) -> None:
    for c in checks:
        print(f" {MARK[c.status]} {c.name}: {c.detail}".rstrip(": "), file=stream)
        if c.status != "ok" and c.fix:
            for line in c.fix.splitlines():
                print(f"     → {line}", file=stream)


def doctor(as_json: bool = False) -> int:
    checks = run_checks()
    failed = [c for c in checks if c.status == "fail"]
    if as_json:
        print(json.dumps({"ok": not failed, "checks": [asdict(c) for c in checks]}, indent=2))
        return 1 if failed else 0
    print("ks-agent-narrator doctor\n")
    print_checks(checks)
    warned = [c for c in checks if c.status == "warn"]
    print()
    if failed:
        print(f"{len(failed)} problem(s) to fix" + (f", {len(warned)} warning(s)." if warned else "."))
    else:
        print("Everything checks out." + (f" {len(warned)} warning(s)." if warned else ""))
    return 1 if failed else 0
