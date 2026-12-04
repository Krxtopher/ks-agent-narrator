"""Make a bare desktop-app environment usable.

Desktop apps start MCP servers with a minimal environment: PATH is often just
/usr/bin:/bin, which hides Homebrew's mpv, and variables set in the user's
shell profile (ELEVENLABS_API_KEY, AWS_PROFILE) are missing. Borrow them from
the user's login shell, the way editors like VS Code do. Values already in
the environment (for example from the MCP config's "env") always win.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading

BORROWED_PREFIXES = ("AWS_", "ELEVENLABS_", "KS_AGENT_NARRATOR_")
EXTRA_PATH_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin")
SHELL_TIMEOUT = 10
_MARKER = "__KS_AGENT_NARRATOR_ENV__"

_lock = threading.Lock()
_borrowed: list[str] | None = None


def log(msg: str) -> None:
    print(f"[ks-agent-narrator] {msg}", file=sys.stderr, flush=True)


def login_shell_env() -> dict[str, str]:
    """The user's login-shell environment, or {} if it can't be read."""
    if os.name == "nt" or os.environ.get("KS_AGENT_NARRATOR_NO_SHELL_ENV"):
        return {}
    shell = os.environ.get("SHELL") or "/bin/zsh"
    if not os.path.exists(shell):
        return {}
    try:
        proc = subprocess.run(
            [shell, "-l", "-i", "-c", f"printf {_MARKER}; env -0"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=SHELL_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"couldn't read the login shell's environment: {e}")
        return {}
    out = proc.stdout.decode("utf-8", "replace")
    if _MARKER not in out:
        return {}
    env = {}
    for item in out.split(_MARKER, 1)[1].split("\0"):
        key, sep, value = item.partition("=")
        if sep and key:
            env[key] = value
    return env


def merge_env(current: dict[str, str], shell: dict[str, str]) -> dict[str, str]:
    """current plus the narrator's variables from shell (current wins), with
    PATH extended by the shell's PATH and common install folders."""
    env = dict(current)
    for key, value in shell.items():
        if key.startswith(BORROWED_PREFIXES) and key not in env:
            env[key] = value
    parts: list[str] = []
    extra = os.pathsep.join(os.path.expanduser(d) for d in EXTRA_PATH_DIRS) if os.name != "nt" else ""
    for chunk in (current.get("PATH", ""), shell.get("PATH", ""), extra):
        for d in chunk.split(os.pathsep):
            if d and d not in parts:
                parts.append(d)
    env["PATH"] = os.pathsep.join(parts)
    return env


def borrow_login_env() -> list[str]:
    """Update os.environ from the login shell, once per process. Returns the
    names of variables borrowed (besides PATH). Never logs values."""
    global _borrowed
    with _lock:
        if _borrowed is None:
            merged = merge_env(dict(os.environ), login_shell_env())
            _borrowed = sorted(k for k in merged if k not in os.environ)
            os.environ.update(merged)
            log(f"from login shell: PATH{', ' + ', '.join(_borrowed) if _borrowed else ''}")
        return list(_borrowed)


def find_player() -> list[str] | None:
    """The audio player's base command: KS_AGENT_NARRATOR_PLAYER, else mpv, else ffplay."""
    override = os.environ.get("KS_AGENT_NARRATOR_PLAYER")
    if override:
        import shlex

        return shlex.split(override)
    for name in ("mpv", "ffplay"):
        path = shutil.which(name)
        if path:
            return [path]
    return None
