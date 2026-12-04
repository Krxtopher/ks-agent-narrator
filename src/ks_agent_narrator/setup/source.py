"""Where this copy of ks-agent-narrator came from, and the command that runs it.

Clients start the server with uvx and a requirement that names the package
source, e.g. ``ks-agent-narrator[kokoro] @ git+file:///path/repo@main``. Setup reads
the source this copy was installed from (the direct_url.json that pip and uv
record, PEP 610), so the clients run the same thing the user just ran.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

from ks_agent_narrator import env

DIST = "ks-agent-narrator"
# uvx picks the newest Python it can find, which can be newer than Kokoro's
# onnxruntime has wheels for. Pin one that every engine supports.
PYTHON = "3.12"


def installed_source() -> str | None:
    """The package source as a PEP 508 URL (without extras), e.g.
    "git+file:///repo@branch", or None if installed from an index."""
    try:
        raw = metadata.distribution(DIST).read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    if not raw:
        return None
    try:
        info = json.loads(raw)
    except ValueError:
        return None
    url = info.get("url")
    if not url:
        return None
    vcs = info.get("vcs_info")
    if vcs:
        rev = vcs.get("requested_revision")
        return f"{vcs.get('vcs', 'git')}+{url}{'@' + rev if rev else ''}"
    return url  # a local folder (file://...) or an archive


def requirement(source: str | None, extras: list[str]) -> str:
    """A uvx --from requirement for these extras."""
    name = f"{DIST}[{','.join(sorted(set(extras)))}]" if extras else DIST
    if not source:
        return name
    if source.startswith(DIST):  # already a full requirement: swap in our extras
        source = source.split("@", 1)[1].strip() if "@" in source else ""
        return f"{name} @ {source}" if source else name
    return f"{name} @ {source}"


def find_uvx() -> str | None:
    """uvx's absolute path, also when PATH is a desktop app's bare one."""
    env.borrow_login_env()
    found = shutil.which("uvx")
    if found:
        return found  # not resolved: Homebrew's link survives upgrades, the Cellar path doesn't
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.cargo/bin"):
        p = Path(os.path.expanduser(d)) / "uvx"
        if p.exists():
            return str(p)
    return None


@dataclass
class ServerCommand:
    """How a client starts ks-agent-narrator: base + ["mcp"]. The same base runs
    `check` and `say` in setup and doctor, so they test what clients run."""

    base: list[str]
    env: dict[str, str] = field(default_factory=dict)

    def mcp(self) -> tuple[str, list[str]]:
        return self.base[0], [*self.base[1:], "mcp"]

    def run_args(self, *args: str) -> list[str]:
        return [*self.base, *args]

    def display(self, *args: str) -> str:
        return shlex.join(self.run_args(*args))

    def to_json(self) -> dict:
        return {"base": self.base, "env": self.env}

    @classmethod
    def from_json(cls, data: dict) -> "ServerCommand | None":
        base = data.get("base") if isinstance(data, dict) else None
        if not base or not all(isinstance(x, str) for x in base):
            return None
        return cls(list(base), dict(data.get("env") or {}))


def uvx_command(uvx: str, source: str | None, extras: list[str]) -> ServerCommand:
    return ServerCommand([uvx, "--python", PYTHON, "--from", requirement(source, extras), "ks-agent-narrator"])


def cli_hint(*args: str) -> str:
    """How the user runs `ks-agent-narrate <args>` from a terminal."""
    if shutil.which("ks-agent-narrate"):
        return shlex.join(["ks-agent-narrate", *args])
    src = installed_source()
    if src:
        return shlex.join(["uvx", "--python", PYTHON, "--from", requirement(src, []), "ks-agent-narrate", *args])
    return shlex.join(["ks-agent-narrate", *args])


def doctor_hint() -> str:
    return f"For a full check, run `{cli_hint('doctor')}` in a terminal."
