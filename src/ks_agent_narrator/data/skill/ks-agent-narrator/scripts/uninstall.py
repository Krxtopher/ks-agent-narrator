"""Remove Agent Narrator from this computer: undo what setup did.

Setup copies this file into the ks-agent-narrator skill it installs, so the
uninstall steps always match the version that set things up, even after the
repo has moved on or the ks-agent-narrate command is gone. It uses only the
Python standard library (3.9 or newer) and imports nothing from the package.
`ks-agent-narrate uninstall` runs this same file.

    uninstall.py --dry-run       # list what would be removed; change nothing
    uninstall.py                 # list it, ask, then remove it
    uninstall.py --yes           # no questions (for agents, after a dry run)

It works out everything to remove before touching anything, then:

1. stops anything playing and Kokoro's background voice process,
2. takes the narrator out of each app's settings (backing each file up first)
   and deletes the skill setup wrote, leaving a skill it didn't write alone,
3. deletes the ElevenLabs key from the Keychain or the credentials file,
4. deletes the settings folder (kept by default when it holds the user's own
   personalities or voices) and the cache, including Kokoro's voice model,
5. removes the ks-agent-narrate command, last.

Every location honours the same environment overrides as the package, so the
tests run it against temp folders, a fake Keychain and a fake uv.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

APP = "ks-agent-narrator"
SERVER_NAME = "ks-agent-narrator"
SKILL_NAME = "ks-agent-narrator"
MANAGED_MARK = "managed-by: ks-agent-narrator setup"
KEY_NAME = "ELEVENLABS_API_KEY"
DIST = "ks-agent-narrator"
UV_TIMEOUT = 120


# ─── Where things are (kept in step with paths.py and setup/clients.py) ─────


def home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def config_dir() -> Path:
    override = os.environ.get("KS_AGENT_NARRATOR_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config") / APP


def cache_dir() -> Path:
    override = os.environ.get("KS_AGENT_NARRATOR_CACHE_DIR")
    if override:
        return Path(override).expanduser()
    return Path(os.environ.get("XDG_CACHE_HOME") or home() / ".cache") / APP


def bus_dir() -> Path:
    override = os.environ.get("KS_AGENT_NARRATOR_BUS_DIR")
    return Path(override).expanduser() if override else cache_dir() / "bus"


def kokoro_dir() -> Path:
    override = os.environ.get("KS_AGENT_NARRATOR_KOKORO_DIR")
    return Path(override).expanduser() if override else cache_dir() / "kokoro"


def kokoro_socket() -> Path:
    override = os.environ.get("KS_AGENT_NARRATOR_KOKORO_SOCKET")
    if override:
        return Path(override).expanduser()
    path = kokoro_dir() / "run" / "daemon.sock"
    if len(str(path)) < 100:
        return path
    digest = hashlib.sha1(str(path).encode()).hexdigest()[:10]
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"ks-agent-narrator-{uid}" / f"{digest}.sock"


def credentials_file() -> Path:
    return config_dir() / "credentials"


def _app_support(h: Path) -> Path:
    if sys.platform == "darwin":
        return h / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or h / ".config")


class Client:
    def __init__(self, key: str, label: str, kind: str, restart: str):
        self.key, self.label, self.kind, self.restart = key, label, kind, restart

    def config_path(self) -> Path | None:
        h = home()
        if self.key == "claude-code":
            base = os.environ.get("CLAUDE_CONFIG_DIR")
            return Path(base) / ".claude.json" if base else h / ".claude.json"
        if self.key == "claude-desktop":
            return _app_support(h) / "Claude" / "claude_desktop_config.json"
        if self.key == "claude-desktop-3p":
            return _app_support(h) / "Claude-3p" / "claude_desktop_config.json"
        if self.key == "kiro":
            return h / ".kiro" / "settings" / "mcp.json"
        if self.key == "cursor":
            return h / ".cursor" / "mcp.json"
        if self.key == "codex":
            return Path(os.environ.get("CODEX_HOME") or h / ".codex") / "config.toml"
        return None

    def skill_dir(self) -> Path | None:
        h = home()
        root = {
            "claude-code": h / ".claude" / "skills",
            "kiro": h / ".kiro" / "skills",
            "codex": h / ".agents" / "skills",
            "cursor": h / ".cursor" / "skills",
        }.get(self.key)
        return root / SKILL_NAME if root else None

    def detected(self) -> bool:
        if self.key == "quick":
            return any(p.exists() for p in (Path("/Applications/Amazon Quick.app"),
                                            home() / "Applications" / "Amazon Quick.app"))
        return True


CLIENTS = [
    Client("claude-code", "Claude Code", "json", "Start a new Claude Code session (or run /mcp)."),
    Client("claude-desktop", "Claude Desktop", "json", "Quit Claude Desktop (Cmd-Q) and open it again."),
    Client("claude-desktop-3p", "Claude Desktop (3P)", "json", "Quit Claude Desktop (Cmd-Q) and open it again."),
    Client("kiro", "Kiro", "json", "Reconnect the server in Kiro's MCP panel, or restart Kiro."),
    Client("codex", "Codex", "toml", "Start a new Codex session."),
    Client("cursor", "Cursor", "json", "Turn the server on in Cursor Settings > MCP, or restart Cursor."),
    Client("quick", "Amazon Quick", "manual", "Add it under Quick's MCP settings."),
]


# ─── Files ──────────────────────────────────────────────────────────────────


class Problem(Exception):
    """Something that stopped one step, in words the user can act on."""


def backup(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = path.with_name(f"{path.name}.ks-agent-narrator-backup-{stamp}")
    n = 1
    while dest.exists():
        n += 1
        dest = path.with_name(f"{path.name}.ks-agent-narrator-backup-{stamp}-{n}")
    shutil.copy2(path, dest)
    return dest


def write_atomic(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    tmp = path.with_name(f".{path.name}.ks-agent-narrator-tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_json(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise Problem(f"{path} isn't valid JSON ({e}). Fix or move it, then run uninstall again.") from None
    if not isinstance(data, dict):
        raise Problem(f"{path} should hold a JSON object.")
    return data


_TABLE = re.compile(r'^\s*\[\s*mcp_servers\s*\.\s*(?:"ks-agent-narrator"|ks-agent-narrator)\s*(\.[^\]]*)?\]\s*(#.*)?$')
_HEADER = re.compile(r"^\s*\[")


def toml_without_ours(text: str) -> str:
    out, skipping = [], False
    for line in text.splitlines(keepends=True):
        if _HEADER.match(line):
            skipping = bool(_TABLE.match(line))
        if not skipping:
            out.append(line)
    text = "".join(out).rstrip()
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text + "\n" if text else ""


def check_toml(text: str, path: Path) -> None:
    try:
        import tomllib
    except ImportError:  # Python before 3.11: skip the check
        return
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise Problem(f"{path} isn't valid TOML ({e}). Fix or move it, then run uninstall again.") from None


def has_entry(client: Client) -> bool:
    path = client.config_path()
    if path is None or not path.exists():
        return False
    if client.kind == "json":
        servers = load_json(path).get("mcpServers")
        return isinstance(servers, dict) and SERVER_NAME in servers
    text = path.read_text(encoding="utf-8")
    check_toml(text, path)
    return any(_TABLE.match(line) for line in text.splitlines())


def unregister(client: Client) -> str:
    path = client.config_path()
    if client.kind == "json":
        data = load_json(path)
        servers = dict(data.get("mcpServers") or {})
        servers.pop(SERVER_NAME, None)
        data["mcpServers"] = servers
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    else:
        text = toml_without_ours(path.read_text(encoding="utf-8"))
        check_toml(text, path)  # never write a file Codex can't read
    saved = backup(path)
    write_atomic(path, text)
    if has_entry(client):
        raise Problem(f"{path} changed while uninstall was writing it (is {client.label} saving it?). "
                      "Run uninstall again.")
    return f"Took the narrator out of {client.label} (backup: {saved})"


def skill_is_ours(client: Client) -> bool | None:
    """True if setup wrote the skill, False if someone else did, None if there's none."""
    d = client.skill_dir()
    f = d / "SKILL.md" if d else None
    if f is None or not f.exists():
        return None
    return MANAGED_MARK in f.read_text(encoding="utf-8", errors="replace")


def remove_skill(client: Client) -> str:
    d = client.skill_dir()
    for f in (d / "SKILL.md", d / "scripts" / "uninstall.py"):
        if f.exists():
            f.unlink()
    shutil.rmtree(d / "scripts" / "__pycache__", ignore_errors=True)
    for folder in (d / "scripts", d):
        try:
            folder.rmdir()  # only when nothing else is in it
        except OSError:
            pass
    if d.exists():
        return f"Removed {client.label}'s narrator skill (kept {d}, which holds other files)"
    return f"Removed {client.label}'s narrator skill"


# ─── The ElevenLabs key ─────────────────────────────────────────────────────


def security_tool() -> list[str] | None:
    override = os.environ.get("KS_AGENT_NARRATOR_SECURITY")
    if override:
        return shlex.split(override)
    if sys.platform != "darwin":
        return None
    found = shutil.which("security") or ("/usr/bin/security" if os.path.exists("/usr/bin/security") else None)
    return [found] if found else None


def key_in_keychain() -> bool:
    tool = security_tool()
    if tool is None:
        return False
    try:
        r = subprocess.run([*tool, "find-generic-password", "-s", APP, "-a", KEY_NAME],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def delete_key_from_keychain() -> str:
    tool = security_tool()
    try:
        r = subprocess.run([*tool, "delete-generic-password", "-s", APP, "-a", KEY_NAME],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        r = None
    if r is None or r.returncode != 0:
        raise Problem("Couldn't delete the ElevenLabs key from the Keychain (it may be locked). Unlock it and "
                      f"run uninstall again, or delete the item named {APP!r} in Keychain Access.")
    return "Deleted the ElevenLabs key from the macOS Keychain"


def read_credentials() -> dict[str, str]:
    try:
        text = credentials_file().read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, sep, value = line.partition("=")
            if sep:
                out[key.strip()] = value.strip()
    return out


def delete_key_from_file() -> str:
    path = credentials_file()
    kept = [line for line in path.read_text(encoding="utf-8").splitlines(keepends=True)
            if line.partition("=")[0].strip() != KEY_NAME]
    if any(line.strip() and not line.lstrip().startswith("#") for line in kept):
        write_atomic(path, "".join(kept))
    else:
        path.unlink()
    return f"Deleted the ElevenLabs key from {path}"


# ─── Stopping what's running ────────────────────────────────────────────────


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def stop_everything() -> str:
    queue = bus_dir() / "queue"
    if queue.is_dir():
        for entry in queue.glob("*.json"):
            try:
                pid = int(json.loads(entry.read_text(encoding="utf-8")).get("player_pid") or 0)
            except (OSError, ValueError, AttributeError):
                pid = 0
            if pid and pid != os.getpid() and _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
    pid = 0
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(str(kokoro_socket()))
            s.sendall(b'{"op": "ping"}\n')
            reply = b""
            while b"\n" not in reply:
                chunk = s.recv(4096)
                if not chunk:
                    break
                reply += chunk
        pid = int(json.loads(reply.split(b"\n", 1)[0]).get("pid") or 0)
    except (OSError, ValueError, AttributeError):
        pass
    if pid > 0:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.1)
    return "Stopped any narration and Kokoro's background voice process"


# ─── The command ────────────────────────────────────────────────────────────


def find_uv() -> str | None:
    override = os.environ.get("KS_AGENT_NARRATOR_UV")
    if override:
        return override
    found = shutil.which("uv")
    if found:
        return found
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.cargo/bin"):
        p = Path(os.path.expanduser(d)) / "uv"
        if p.exists():
            return str(p)
    return None


def run_uv(uv: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([uv, *args], capture_output=True, text=True, timeout=UV_TIMEOUT, stdin=subprocess.DEVNULL)


def installed_as_uv_tool(uv: str) -> bool:
    try:
        r = run_uv(uv, "tool", "list")
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and any(line.split(" ")[0] == DIST for line in r.stdout.splitlines())


def uninstall_command(uv: str) -> str:
    try:
        r = run_uv(uv, "tool", "uninstall", DIST)
    except subprocess.TimeoutExpired:
        raise Problem(f"uv took longer than {UV_TIMEOUT} seconds to remove the command. "
                      f"Run `uv tool uninstall {DIST}` yourself later.") from None
    except OSError as e:
        raise Problem(f"Couldn't run uv ({e}). Run `uv tool uninstall {DIST}` yourself.") from None
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()
        raise Problem(f"Couldn't remove the ks-agent-narrate command: {detail[-1] if detail else r.returncode}. "
                      f"Run `uv tool uninstall {DIST}` yourself to try again.")
    return "Removed the ks-agent-narrate command"


# ─── Planning ───────────────────────────────────────────────────────────────


class Action:
    def __init__(self, what: str, run, group: str):
        self.what, self.run, self.group = what, run, group


class Plan:
    def __init__(self):
        self.actions: list[Action] = []
        self.notes: list[str] = []
        self.restarts: list[str] = []


def user_creations(folder: Path) -> list[str]:
    found = []
    d = folder / "personalities"
    if d.is_dir():
        found += [f"the {p.name} personality" for p in sorted(d.iterdir()) if p.is_dir()]
    d = folder / "voices"
    if d.is_dir():
        found += [f"your {p.stem} voices" for p in sorted(d.glob("*.yaml"))]
    return found


def _rmtree(path: Path, what: str):
    def go() -> str:
        shutil.rmtree(path)
        return f"Deleted {what} ({path})"
    return go


def plan_apps(plan: Plan, wanted: list[Client]) -> None:
    for client in wanted:
        if client.kind == "manual":
            if client.detected():
                plan.notes.append(f"{client.label}: if you added the narrator there, remove the ks-agent-narrator "
                                  "server from Quick's MCP settings yourself (uninstall can't reach them).")
            continue
        try:
            present = has_entry(client)
        except (Problem, OSError, UnicodeDecodeError) as e:
            plan.notes.append(f"{client.label}: left alone, because {e}")
            present = False
        if present:
            plan.actions.append(Action(f"take the narrator out of {client.label} ({client.config_path()})",
                                       lambda c=client: unregister(c), "Apps"))
            plan.restarts.append(f"{client.label}: {client.restart}")
        ours = skill_is_ours(client)
        if ours:
            plan.actions.append(Action(f"remove {client.label}'s narrator skill ({client.skill_dir()})",
                                       lambda c=client: remove_skill(c), "Apps"))
        elif ours is False:
            plan.notes.append(f"{client.label}: left {client.skill_dir()} alone, because setup didn't write it.")


def plan_files(plan: Plan, args: argparse.Namespace, ask) -> None:
    settings_dir, cache = config_dir(), cache_dir()
    creations = user_creations(settings_dir) if settings_dir.exists() else []
    settings = args.settings
    if settings_dir.exists() and settings is None:
        if creations:
            listed = ", ".join(creations[:5]) + (f" and {len(creations) - 5} more" if len(creations) > 5 else "")
            print(f"Your settings folder holds things you made: {listed}.", flush=True)
            settings = "remove" if ask("Delete them along with your settings?", False) else "keep"
        else:
            settings = "remove"

    in_keychain = key_in_keychain()
    in_file = KEY_NAME in read_credentials()
    if args.keep_key:
        if in_keychain or in_file:
            plan.notes.append("Kept your ElevenLabs key, as asked.")
        if in_file and settings == "remove":
            plan.notes.append(f"Your key is in {credentials_file()}, which goes with the settings folder. "
                              "Pass --settings keep to keep it.")
    else:
        if in_keychain:
            plan.actions.append(Action("delete the ElevenLabs key from the macOS Keychain",
                                       delete_key_from_keychain, "Key"))
        if in_file and settings == "keep":
            plan.actions.append(Action(f"delete the ElevenLabs key from {credentials_file()}",
                                       delete_key_from_file, "Key"))
    if os.environ.get(KEY_NAME, "").strip():
        plan.notes.append(f"{KEY_NAME} is also set in your environment (your shell profile or an app's settings). "
                          "Uninstall leaves that alone; remove it there if you no longer want it.")

    if settings_dir.exists():
        if settings == "remove":
            what = "your settings" + (", personalities and voices" if creations else "")
            plan.actions.append(Action(f"delete {what} ({settings_dir})", _rmtree(settings_dir, what), "Files"))
        else:
            plan.notes.append(f"Kept your settings, personalities and voices in {settings_dir}.")
    if cache.exists():
        plan.actions.append(Action(f"delete the cache, including Kokoro's voice model ({cache})",
                                   _rmtree(cache, "the cache"), "Files"))
    model = kokoro_dir()
    if model.exists() and cache not in model.parents:
        plan.actions.append(Action(f"delete Kokoro's voice model ({model})",
                                   _rmtree(model, "Kokoro's voice model"), "Files"))


def plan_command(plan: Plan, args: argparse.Namespace) -> None:
    uv = find_uv()
    if args.keep_command:
        plan.notes.append("Kept the ks-agent-narrate command, as asked.")
    elif uv and installed_as_uv_tool(uv):
        plan.actions.append(Action("remove the ks-agent-narrate command", lambda: uninstall_command(uv), "Command"))
    if uv:
        # Cleaning uv's cache waits for every app running a uvx server to quit, so it's left to the user.
        plan.notes.append(f"uv keeps cached copies of the narrator. To free that space, quit your AI apps and run "
                          f"`uv cache clean {DIST}`.")


# ─── Running it ─────────────────────────────────────────────────────────────


TITLES = {"Apps": "Your apps", "Key": "Your ElevenLabs key", "Files": "Settings and downloads",
          "Command": "The ks-agent-narrate command"}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="uninstall", description="Remove Agent Narrator from this computer.")
    p.add_argument("--clients", help="Apps to remove it from: comma-separated keys, 'all' (default) or 'none'")
    p.add_argument("--settings", choices=["remove", "keep"],
                   help="Your settings folder (default: remove it, but keep it when it holds your own "
                        "personalities or voices unless you say otherwise when asked)")
    p.add_argument("--keep-key", action="store_true", help="Leave the ElevenLabs key where it is")
    p.add_argument("--keep-command", action="store_true", help="Leave the ks-agent-narrate command installed")
    p.add_argument("--yes", "-y", action="store_true", help="Never prompt; use flags and defaults")
    p.add_argument("--dry-run", action="store_true", help="List what would be removed, change nothing")
    args = p.parse_args(argv)
    interactive = sys.stdin.isatty() and not args.yes

    def ask(question: str, default: bool) -> bool:
        if not interactive:
            return default
        try:
            a = input(f"{question} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
        except EOFError:
            return default
        return default if not a else a in ("y", "yes")

    print("Agent Narrator uninstall" + ("  (dry run: nothing will change)" if args.dry_run else ""), flush=True)
    by_key = {c.key: c for c in CLIENTS}
    if args.clients in (None, "all"):
        wanted = list(CLIENTS)
    elif args.clients == "none":
        wanted = []
    else:
        keys = [k.strip() for k in args.clients.split(",") if k.strip()]
        unknown = [k for k in keys if k not in by_key]
        if unknown:
            print(f"Unknown app {unknown[0]!r}. Choose from: {', '.join(by_key)}.")
            return 2
        wanted = [by_key[k] for k in keys]

    plan = Plan()
    plan_apps(plan, wanted)
    plan_files(plan, args, ask)
    plan_command(plan, args)

    if not plan.actions:
        print("\nThere's nothing to remove: the narrator isn't set up on this computer.")
        for note in plan.notes:
            print(f"Note: {note}")
        return 0

    if args.dry_run or interactive:
        print("\nThis would:")
        for a in plan.actions:
            print(f"  - {a.what}")
        for note in plan.notes:
            print(f"Note: {note}")
        if args.dry_run:
            print("\nNothing was changed. Run it again without --dry-run to remove all of this.")
            return 0
        if not ask("Go ahead?", False):
            print("Nothing was changed.")
            return 1

    print("\n1. Stopping the narrator", flush=True)
    print(f"   ✓ {stop_everything()}", flush=True)
    failures = 0
    groups = list(dict.fromkeys(a.group for a in plan.actions))
    for n, group in enumerate(groups, 2):
        print(f"\n{n}. {TITLES[group]}", flush=True)
        for a in (a for a in plan.actions if a.group == group):
            try:
                print(f"   ✓ {a.run()}", flush=True)
            except (Problem, OSError) as e:
                print(f"   ✗ {e}", flush=True)
                failures += 1

    print()
    for note in plan.notes:
        print(f"Note: {note}")
    if failures:
        print("Not quite done. Fix the problems above, then run uninstall again: it only removes what's left.")
        return 1
    print("Done. Agent Narrator is uninstalled.")
    if plan.restarts:
        print("Restart these apps so they stop looking for it:")
        for r in plan.restarts:
            print(f"  - {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
