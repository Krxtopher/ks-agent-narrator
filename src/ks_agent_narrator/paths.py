"""Where ks-agent-narrator keeps files on the user's machine.

Every location can be overridden with an environment variable, which the
tests use to stay out of the real folders.
"""

from __future__ import annotations

import os
from pathlib import Path

APP = "ks-agent-narrator"


def _base(xdg_var: str, xdg_default: str, windows_var: str, windows_default: str) -> Path:
    if os.name == "nt":
        return Path(os.environ.get(windows_var) or Path.home() / windows_default)
    return Path(os.environ.get(xdg_var) or Path.home() / xdg_default)


def config_dir() -> Path:
    """User settings, personalities and voices: ~/.config/ks-agent-narrator."""
    override = os.environ.get("KS_AGENT_NARRATOR_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    return _base("XDG_CONFIG_HOME", ".config", "APPDATA", "AppData/Roaming") / APP


def cache_dir() -> Path:
    """Disposable state: the speech queue and session records."""
    override = os.environ.get("KS_AGENT_NARRATOR_CACHE_DIR")
    if override:
        return Path(override).expanduser()
    return _base("XDG_CACHE_HOME", ".cache", "LOCALAPPDATA", "AppData/Local") / APP


def bus_dir() -> Path:
    """The shared speech queue."""
    override = os.environ.get("KS_AGENT_NARRATOR_BUS_DIR")
    return Path(override).expanduser() if override else cache_dir() / "bus"


def data_dir() -> Path:
    """Files shipped with the package: shared steering and personalities."""
    return Path(__file__).resolve().parent / "data"


def ensure_dir(path: Path) -> Path:
    """Create a folder (and parents) readable only by the user."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path
