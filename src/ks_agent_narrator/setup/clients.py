"""The MCP clients setup knows: where they keep MCP config and skills, and how
to register ks-agent-narrator in each.

Every change backs the file up first (<file>.ks-agent-narrator-backup-<time>), is
written atomically with the file's mode kept, and is skipped when nothing
would change. An existing ks-agent-narrator entry is replaced, keeping its "env".
All paths derive from the home folder, so the tests point HOME at a temp dir.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ks_agent_narrator.setup.source import ServerCommand

SERVER_NAME = "ks-agent-narrator"
SKILL_NAME = "ks-agent-narrator"
MANAGED_MARK = "managed-by: ks-agent-narrator setup"


def home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def _app_support(h: Path) -> Path:
    """The per-user application-data folder desktop apps use."""
    if sys.platform == "darwin":
        return h / "Library" / "Application Support"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or h / "AppData" / "Roaming")
    return Path(os.environ.get("XDG_CONFIG_HOME") or h / ".config")


@dataclass(frozen=True)
class Client:
    key: str
    label: str
    kind: str  # "json" | "toml" | "manual"
    restart: str  # how to make the client pick up the change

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
        """Where this client reads user skills, or None if it doesn't (it
        relies on the server's MCP instructions instead)."""
        h = home()
        root = {
            "claude-code": h / ".claude" / "skills",
            "kiro": h / ".kiro" / "skills",
            "codex": h / ".agents" / "skills",
            "cursor": h / ".cursor" / "skills",
        }.get(self.key)
        return root / SKILL_NAME if root else None

    def detected(self) -> bool:
        h = home()
        if self.key == "claude-code":
            return (self.config_path().exists() or (h / ".claude").is_dir()
                    or bool(shutil.which("claude")))
        if self.key in ("claude-desktop", "claude-desktop-3p"):
            return self.config_path().parent.is_dir()
        if self.key == "kiro":
            return (h / ".kiro").is_dir()
        if self.key == "cursor":
            return (h / ".cursor").is_dir()
        if self.key == "codex":
            return self.config_path().parent.is_dir() or bool(shutil.which("codex"))
        if self.key == "quick":
            return any(Path(p).exists() for p in ("/Applications/Amazon Quick.app",
                                                   str(h / "Applications" / "Amazon Quick.app")))
        return False


CLIENTS: list[Client] = [
    Client("claude-code", "Claude Code", "json", "Start a new Claude Code session (or run /mcp)."),
    Client("claude-desktop", "Claude Desktop", "json", "Quit Claude Desktop (Cmd-Q) and open it again."),
    Client("claude-desktop-3p", "Claude Desktop (3P)", "json", "Quit Claude Desktop (Cmd-Q) and open it again."),
    Client("kiro", "Kiro", "json", "Reconnect the server in Kiro's MCP panel, or restart Kiro."),
    Client("codex", "Codex", "toml", "Start a new Codex session."),
    Client("cursor", "Cursor", "json", "Turn the server on in Cursor Settings > MCP, or restart Cursor."),
    Client("quick", "Amazon Quick", "manual", "Add it under Quick's MCP settings."),
]


def by_key(key: str) -> Client:
    for c in CLIENTS:
        if c.key == key:
            return c
    raise KeyError(key)


# ─── Files ──────────────────────────────────────────────────────────────────


def backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    dest = path.with_name(f"{path.name}.ks-agent-narrator-backup-{time.strftime('%Y%m%d-%H%M%S')}")
    n = 1
    while dest.exists():
        n += 1
        dest = path.with_name(f"{path.name}.ks-agent-narrator-backup-{time.strftime('%Y%m%d-%H%M%S')}-{n}")
    shutil.copy2(path, dest)
    return dest


def write_atomic(path: Path, text: str, default_mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else default_mode
    tmp = path.with_name(f".{path.name}.ks-agent-narrator-tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


class ConfigFileError(Exception):
    pass


# ─── Entries ────────────────────────────────────────────────────────────────


def entry_for(client: Client, command: ServerCommand, keep_env: dict[str, str] | None = None) -> dict[str, Any]:
    exe, args = command.mcp()
    entry: dict[str, Any] = {}
    if client.key == "claude-code":
        entry["type"] = "stdio"
    entry["command"] = exe
    entry["args"] = args
    merged = {**(keep_env or {}), **command.env}
    if merged:
        entry["env"] = merged
    return entry


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ConfigFileError(f"{path} isn't valid JSON ({e}). Fix or move it, then run setup again.") from None
    if not isinstance(data, dict):
        raise ConfigFileError(f"{path} should hold a JSON object.")
    return data


# Codex: config.toml, edited as text so the rest of the file is untouched.

_TABLE = re.compile(r'^\s*\[\s*mcp_servers\s*\.\s*(?:"ks-agent-narrator"|ks-agent-narrator)\s*(\.[^\]]*)?\]\s*(#.*)?$')
_HEADER = re.compile(r"^\s*\[")


def _toml_load(text: str, path: Path) -> dict[str, Any] | None:
    try:
        import tomllib
    except ImportError:  # Python 3.10: skip validation
        return None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigFileError(f"{path} isn't valid TOML ({e}). Fix or move it, then run setup again.") from None


def _toml_without_ours(text: str) -> str:
    out, skipping = [], False
    for line in text.splitlines(keepends=True):
        if _HEADER.match(line):
            skipping = bool(_TABLE.match(line))
        if not skipping:
            out.append(line)
    return "".join(out)


def _toml_str(value: str) -> str:
    return json.dumps(value)  # a valid TOML basic string


def _toml_block(entry: dict[str, Any]) -> str:
    lines = [f"[mcp_servers.{SERVER_NAME}]",
             f"command = {_toml_str(entry['command'])}",
             f"args = [{', '.join(_toml_str(a) for a in entry['args'])}]"]
    if entry.get("env"):
        lines += ["", f"[mcp_servers.{SERVER_NAME}.env]"]
        lines += [f"{_toml_str(k)} = {_toml_str(str(v))}" for k, v in entry["env"].items()]
    return "\n".join(lines) + "\n"


# ─── Reading and writing a client's entry ───────────────────────────────────


def current_entry(client: Client) -> dict[str, Any] | None:
    """The client's ks-agent-narrator entry, or None. Raises ConfigFileError for a broken file."""
    path = client.config_path()
    if path is None or not path.exists():
        return None
    if client.kind == "json":
        servers = _load_json(path).get("mcpServers")
        entry = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
        return entry if isinstance(entry, dict) else None
    text = path.read_text(encoding="utf-8")
    data = _toml_load(text, path)
    if data is None:
        return {"command": "?", "args": []} if any(_TABLE.match(l) for l in text.splitlines()) else None
    entry = (data.get("mcp_servers") or {}).get(SERVER_NAME)
    return entry if isinstance(entry, dict) else None


@dataclass
class Change:
    client: Client
    path: Path | None
    changed: bool
    backup: Path | None = None
    message: str = ""


def _norm(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    out = {"command": entry.get("command"), "args": list(entry.get("args") or []),
           "env": dict(entry.get("env") or {})}
    if "type" in entry:
        out["type"] = entry["type"]
    return out


def _same(old: dict[str, Any] | None, new: dict[str, Any]) -> bool:
    return old is not None and _norm(old) == _norm(new)


def register(client: Client, command: ServerCommand, *, dry_run: bool = False) -> Change:
    """Add or update the ks-agent-narrator entry in the client's config."""
    path = client.config_path()
    if client.kind == "manual" or path is None:
        return Change(client, None, False, message=paste_block(command))
    old = current_entry(client)
    keep_env = old.get("env") if isinstance(old, dict) and isinstance(old.get("env"), dict) else None
    entry = entry_for(client, command, keep_env)

    if client.kind == "json":
        data = _load_json(path)
        servers = data.get("mcpServers")
        if servers is not None and not isinstance(servers, dict):
            raise ConfigFileError(f'"mcpServers" in {path} should be an object.')
        if _same(old, entry):
            return Change(client, path, False, message="already registered")
        servers = dict(servers or {})
        servers[SERVER_NAME] = entry
        data["mcpServers"] = servers
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    else:
        original = path.read_text(encoding="utf-8") if path.exists() else ""
        if _same(old, entry):
            return Change(client, path, False, message="already registered")
        rest = _toml_without_ours(original).rstrip()
        text = (rest + "\n\n" if rest else "") + _toml_block(entry)
        _toml_load(text, path)  # never write a file Codex can't read

    if dry_run:
        return Change(client, path, True, message="would update" if old else "would add")
    saved = backup(path)
    write_atomic(path, text)
    if not _same(current_entry(client), entry):
        raise ConfigFileError(f"{path} changed while setup was writing it (is {client.label} saving it?). "
                              "Run setup again.")
    return Change(client, path, True, saved, "updated" if old else "added")


def paste_block(command: ServerCommand) -> str:
    exe, args = command.mcp()
    entry = {"command": exe, "args": args, **({"env": command.env} if command.env else {})}
    return json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2)


def entry_matches(entry: dict[str, Any] | None, command: ServerCommand) -> bool:
    if not entry:
        return False
    exe, args = command.mcp()
    return entry.get("command") == exe and list(entry.get("args") or []) == args


# ─── The trigger skill ──────────────────────────────────────────────────────


UNINSTALL_SCRIPT = Path("scripts") / "uninstall.py"


def _skill_source() -> Path:
    from ks_agent_narrator import paths

    return paths.data_dir() / "skill" / SKILL_NAME


def skill_template() -> str:
    return (_skill_source() / "SKILL.md").read_text(encoding="utf-8")


def uninstall_script() -> str:
    """The uninstall script setup copies into the skill: this version's own
    steps, so uninstalling never depends on what the repo looks like later."""
    return (_skill_source() / UNINSTALL_SCRIPT).read_text(encoding="utf-8")


def uninstall_hint(client: Client) -> str:
    """How an agent runs the uninstall script from the client's skill folder.
    uv is there whenever setup ran, and it supplies a Python if there's none."""
    from ks_agent_narrator.setup.source import PYTHON, find_uvx

    script = str(client.skill_dir() / UNINSTALL_SCRIPT)
    uvx = find_uvx()
    uv = Path(uvx).with_name("uv") if uvx else None
    if uv and uv.exists():
        return shlex.join([str(uv), "run", "--no-project", "--python", PYTHON, script])
    return shlex.join(["python3", script])


def skill_text(doctor: str, uninstall: str = "") -> str:
    return skill_template().replace("{doctor}", doctor).replace("{uninstall}", uninstall)


def skill_state(client: Client, doctor: str) -> str:
    """"none" (client has no skills), "missing", "current", "outdated" or
    "foreign" (a ks-agent-narrator skill that setup didn't write)."""
    d = client.skill_dir()
    if d is None:
        return "none"
    f = d / "SKILL.md"
    if not f.exists():
        return "missing"
    text = f.read_text(encoding="utf-8", errors="replace")
    if MANAGED_MARK not in text:
        return "foreign"
    script = d / UNINSTALL_SCRIPT
    same_script = script.exists() and script.read_text(encoding="utf-8", errors="replace") == uninstall_script()
    return "current" if same_script and text == skill_text(doctor, uninstall_hint(client)) else "outdated"


def install_skill(client: Client, doctor: str, *, dry_run: bool = False) -> str:
    state = skill_state(client, doctor)
    if state in ("none", "current", "foreign"):
        return state
    if not dry_run:
        d = client.skill_dir()
        (d / UNINSTALL_SCRIPT).parent.mkdir(parents=True, exist_ok=True)
        write_atomic(d / UNINSTALL_SCRIPT, uninstall_script(), default_mode=0o644)
        write_atomic(d / "SKILL.md", skill_text(doctor, uninstall_hint(client)), default_mode=0o644)
    return "installed" if state == "missing" else "updated"
