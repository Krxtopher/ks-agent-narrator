"""Secrets the engines need, such as ELEVENLABS_API_KEY.

A secret is looked up in this order, so an explicit setting always wins:

1. the environment (an MCP config's "env" block, or the login shell),
2. ~/.config/ks-agent-narrator/credentials (KEY=value lines, readable only by the user),
3. the macOS Keychain (service "ks-agent-narrator", account = the variable name).

`ks-agent-narrate setup` stores a key with hidden input. Values are never logged.
The Keychain is reached through /usr/bin/security, with the secret passed on
stdin rather than the command line, so it never shows in the process list.
KS_AGENT_NARRATOR_SECURITY points at another `security` binary (the tests use a fake).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ks_agent_narrator import paths

SERVICE = "ks-agent-narrator"
_SAFE = re.compile(r"^[\x21-\x7e]+$")  # printable ASCII, no spaces
_CACHE_SECONDS = 60.0
_cache: dict[str, tuple[float, str]] = {}


def credentials_file() -> Path:
    return paths.config_dir() / "credentials"


def valid_secret(value: str) -> bool:
    return bool(_SAFE.match(value)) and not any(c in value for c in "\"'\\")


# ─── The credentials file ───────────────────────────────────────────────────


def _read_file() -> dict[str, str]:
    try:
        text = credentials_file().read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip().strip("'\"")
    return out


def _write_file(values: dict[str, str]) -> Path:
    path = credentials_file()
    paths.ensure_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("# ks-agent-narrator secrets. Keep this file private (mode 0600).\n")
        for key, value in values.items():
            f.write(f"{key}={value}\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def file_mode_ok() -> bool | None:
    """True if the credentials file is private, False if others can read it,
    None if there is no file (or on Windows, where modes don't apply)."""
    path = credentials_file()
    if not path.exists() or os.name == "nt":
        return None
    return (path.stat().st_mode & 0o077) == 0


# ─── The macOS Keychain ─────────────────────────────────────────────────────


def _security() -> list[str] | None:
    override = os.environ.get("KS_AGENT_NARRATOR_SECURITY")
    if override:
        import shlex

        return shlex.split(override)
    if sys.platform != "darwin":
        return None
    found = shutil.which("security") or ("/usr/bin/security" if os.path.exists("/usr/bin/security") else None)
    return [found] if found else None


def keychain_available() -> bool:
    return _security() is not None


def _keychain_get(name: str) -> str:
    tool = _security()
    if tool is None:
        return ""
    try:
        r = subprocess.run([*tool, "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _keychain_set(name: str, value: str) -> None:
    tool = _security()
    if tool is None:
        raise RuntimeError("The macOS Keychain isn't available here. Store the key in the credentials file instead.")
    # `security -i` reads commands from stdin, so the secret isn't in argv.
    command = f'add-generic-password -U -s {SERVICE} -a {name} -l "ks-agent-narrator {name}" -w "{value}"\n'
    try:
        r = subprocess.run([*tool, "-i"], input=command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"Couldn't save to the Keychain: {type(e).__name__}") from None
    if r.returncode != 0 or _keychain_get(name) != value:
        raise RuntimeError("Couldn't save to the Keychain (it may be locked). Try again, or use the credentials file.")


def _keychain_delete(name: str) -> bool:
    tool = _security()
    if tool is None:
        return False
    try:
        r = subprocess.run([*tool, "delete-generic-password", "-s", SERVICE, "-a", name],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


# ─── Public API ─────────────────────────────────────────────────────────────


def get(name: str) -> str:
    """The secret's value, or "" if it isn't set anywhere."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    hit = _cache.get(name)
    if hit and time.monotonic() - hit[0] < _CACHE_SECONDS:
        return hit[1]
    value = _read_file().get(name, "") or _keychain_get(name)
    _cache[name] = (time.monotonic(), value)
    return value


def source(name: str) -> str | None:
    """Where the secret comes from: "environment", "file", "keychain" or None."""
    if os.environ.get(name, "").strip():
        return "environment"
    if _read_file().get(name):
        return "file"
    if _keychain_get(name):
        return "keychain"
    return None


def store(name: str, value: str, where: str) -> str:
    """Save a secret in "keychain" or "file", removing it from the other place.
    Returns a description of where it went."""
    value = value.strip()
    if not valid_secret(value):
        raise ValueError("That doesn't look like a key: it should be one word of letters, digits and symbols.")
    _cache.pop(name, None)
    if where == "keychain":
        _keychain_set(name, value)
        values = _read_file()
        if values.pop(name, None) is not None:
            _write_file(values)
        return f"the macOS Keychain (service {SERVICE!r}, account {name!r})"
    values = _read_file()
    values[name] = value
    path = _write_file(values)
    _keychain_delete(name)
    return str(path)


def default_store() -> str:
    return "keychain" if keychain_available() else "file"
