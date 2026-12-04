"""The shared speech queue.

Every ks-agent-narrator process on the machine (an MCP server per client, or a
`ks-agent-narrate say`) takes turns through one folder, so narrators never talk
over each other and a new line waits for the previous one instead of cutting
it off.

How it works:

- Each utterance is one small JSON file in ``queue/``. File names start with
  a nanosecond timestamp, so sorting them gives the speaking order. Files are
  written to a temporary name and renamed into place, so readers never see a
  half-written entry and nothing needs locking.
- The process that owns an entry plays it once the entry is the oldest live
  one, then deletes it. Only the head plays, so one narrator speaks at a time.
- An entry whose owner process has died is skipped, so a crash can't block
  the queue.
- While it plays, an entry records its audio player's process id. Stopping
  every narrator deletes all entries and ends those players. It never
  signals the owners, which are long-lived MCP servers.
- ``last.json`` records which session spoke last. A line that had to wait
  behind another session's line, and follows it, starts with an introduction
  ("This is the docs agent.") so the user can tell narrators apart by ear.

Nothing in the queue is ever executed.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ks_agent_narrator import paths

PROTOCOL = 1
POLL_INTERVAL = 0.1
# A line that waited longer than this is dropped when its turn comes, unless
# it's final (end-of-turn lines are always spoken).
STALE_AFTER = 90.0
# A session counts as active this long after it last spoke.
RECENT_WINDOW = 30 * 60.0
# An entry that has been playing this long is treated as hung.
MAX_PLAY_SECONDS = 300.0

INTRO_TEMPLATES = [
    "This is {name}.",
    "{Name} here.",
    "It's {name}.",
    "{Name}, checking in.",
    "{Name}, with an update.",
    "Here's {name}.",
]

_ADJECTIVES = [
    "amber", "brisk", "copper", "dusky", "ember", "fern", "gilded", "hazel",
    "indigo", "jade", "kestrel", "lunar", "maple", "nimble", "olive", "plum",
    "quartz", "russet", "sable", "teal", "umber", "violet", "willow", "zephyr",
]
_NOUNS = [
    "badger", "comet", "delta", "falcon", "harbor", "heron", "lantern",
    "meadow", "otter", "pebble", "quill", "raven", "sparrow", "thistle",
    "tide", "walrus",
]


# ─── Files ──────────────────────────────────────────────────────────────────


def root() -> Path:
    base = paths.bus_dir()
    for sub in (base, base / "queue", base / "sessions"):
        paths.ensure_dir(sub)
    return base


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# ─── Processes ──────────────────────────────────────────────────────────────


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _terminate(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


# ─── Sessions ───────────────────────────────────────────────────────────────


def new_session_id() -> str:
    return f"{secrets.choice(_ADJECTIVES)}-{secrets.choice(_NOUNS)}-{secrets.token_hex(2)}"


def _session_file(session: str) -> Path:
    safe = "".join(c for c in session if c.isalnum() or c in "-_") or "anonymous"
    return root() / "sessions" / f"{safe}.json"


def clean_name(name: str | None) -> str | None:
    return name.strip().rstrip(".!?") or None if name else None


def touch_session(session: str, **fields) -> dict:
    """Record that a session is active, updating any fields given (name,
    engine, voice_id). Returns the stored record."""
    path = _session_file(session)
    data = _read_json(path) or {"session": session}
    data.update({k: v for k, v in fields.items() if v is not None})
    data["last_seen"] = time.time()
    _write_json(path, data)
    return data


def read_session(session: str) -> dict | None:
    return _read_json(_session_file(session))


def active_sessions(exclude: str | None = None) -> list[dict]:
    """Sessions seen within RECENT_WINDOW, most recent first."""
    now = time.time()
    found = []
    for path in (root() / "sessions").glob("*.json"):
        data = _read_json(path)
        if not data:
            continue
        if now - data.get("last_seen", 0) > RECENT_WINDOW:
            _remove(path)
            continue
        if data.get("session") != exclude:
            found.append(data)
    return sorted(found, key=lambda d: d.get("last_seen", 0), reverse=True)


def introduction(name: str, avoid: int | None = None) -> tuple[str, int]:
    """A spoken introduction, never with the template used last."""
    choices = [i for i in range(len(INTRO_TEMPLATES)) if i != avoid] or [0]
    index = secrets.choice(choices)
    return INTRO_TEMPLATES[index].format(name=name, Name=name[:1].upper() + name[1:]), index


# ─── Queue ──────────────────────────────────────────────────────────────────


def _entry_path(entry_id: str) -> Path:
    return root() / "queue" / f"{entry_id}.json"


def enqueue(session: str, name: str | None, engine: str, final: bool = False) -> str:
    """Add a line to the end of the queue, owned by this process. Call it
    before returning to the caller, so rapid-fire lines keep their order."""
    name = clean_name(name)
    touch_session(session, name=name, engine=engine)
    entry_id = f"{time.time_ns():020d}-{os.getpid()}-{secrets.token_hex(2)}"
    _write_json(_entry_path(entry_id), {
        "protocol": PROTOCOL,
        "session": session,
        "name": name or (read_session(session) or {}).get("name"),
        "engine": engine,
        "final": final,
        "created": time.time(),
        "pid": os.getpid(),
        "player_pid": None,
        "started": None,
    })
    return entry_id


def _update(entry_id: str, **fields) -> bool:
    """Update an entry. False if it's gone (the queue was cleared)."""
    path = _entry_path(entry_id)
    data = _read_json(path)
    if data is None:
        return False
    data.update(fields)
    _write_json(path, data)
    return True


def set_owner(entry_id: str, pid: int) -> bool:
    """Hand an entry to another process (a detached `ks-agent-narrate say`)."""
    return _update(entry_id, pid=pid)


def set_player(entry_id: str, pid: int | None) -> bool:
    """Record the player for an entry, so stop_all() can end it."""
    return _update(entry_id, player_pid=pid)


def exists(entry_id: str) -> bool:
    return _entry_path(entry_id).exists()


@dataclass
class Entry:
    path: Path
    data: dict

    @property
    def id(self) -> str:
        return self.path.stem


def live_entries() -> list[Entry]:
    """Entries in speaking order, pruning ones whose owner is gone."""
    now = time.time()
    entries = []
    for path in sorted((root() / "queue").glob("*.json")):
        data = _read_json(path)
        dead = (
            data is None
            or not pid_alive(int(data.get("pid") or 0))
            or (data.get("started") and now - data["started"] > MAX_PLAY_SECONDS)
        )
        if dead:
            # A brand-new file can briefly fail to parse on some filesystems.
            try:
                if data is None and now - path.stat().st_mtime < 5:
                    continue
            except OSError:
                continue
            _remove(path)
            continue
        entries.append(Entry(path, data))
    return entries


@dataclass
class Turn:
    skip: bool  # don't speak: stale, or the queue was cleared
    intro: str | None  # say this first

    def prefix(self, text: str) -> str:
        return f"{self.intro} {text}" if self.intro else text


def _wait_for_head(entry_id: str) -> tuple[Entry | None, bool]:
    """Wait until the entry heads the queue. Returns (entry, queued), where
    queued is True if another session's entry was ever ahead of it."""
    queued = False
    while True:
        entries = live_entries()
        index = next((i for i, e in enumerate(entries) if e.id == entry_id), None)
        if index is None:
            return None, queued
        mine = entries[index]
        if any(e.data.get("session") != mine.data.get("session") for e in entries[:index]):
            queued = True
        if index == 0:
            return mine, queued
        time.sleep(POLL_INTERVAL)


@contextmanager
def turn(entry_id: str) -> Iterator[Turn]:
    """Wait for the entry's turn, yield a Turn, then release the queue."""
    mine, queued = _wait_for_head(entry_id)
    if mine is None:
        yield Turn(skip=True, intro=None)
        return
    data = mine.data
    now = time.time()
    if not data.get("final") and now - data.get("created", now) > STALE_AFTER:
        _remove(mine.path)
        yield Turn(skip=True, intro=None)
        return

    last = _read_json(root() / "last.json") or {}
    follows_other = queued and (
        last.get("session") not in (None, data["session"])
        and now - last.get("ended", 0) < RECENT_WINDOW
    )
    data["started"] = now
    _write_json(mine.path, data)

    intro, template = None, last.get("template")
    if follows_other and data.get("name"):
        intro, template = introduction(data["name"], avoid=template)
    try:
        yield Turn(skip=False, intro=intro)
    finally:
        _write_json(root() / "last.json", {"session": data["session"], "ended": time.time(), "template": template})
        _remove(mine.path)


def stop_all() -> int:
    """Clear the queue and end whatever is playing. Returns entries removed."""
    count = 0
    for path in sorted((root() / "queue").glob("*.json")):
        data = _read_json(path) or {}
        _remove(path)
        count += 1
        player = int(data.get("player_pid") or 0)
        if player and player != os.getpid() and pid_alive(player):
            _terminate(player)
    return count


def status() -> dict:
    return {
        "bus_dir": str(root()),
        "queue": [e.data | {"id": e.id} for e in live_entries()],
        "last": _read_json(root() / "last.json"),
        "sessions": active_sessions(),
    }
