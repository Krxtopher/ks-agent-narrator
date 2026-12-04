"""Kokoro's model files: where they live, checking them, and downloading
them on first use into ~/.cache/ks-agent-narrator/kokoro.

The download runs on a background thread so narrator_start can return at
once and report progress. A lock file stops two narrators downloading at
the same time; progress is the size of the partial file, so any narrator can
report it. Each file is checked against a pinned SHA-256 before it's renamed
into place, so a half-finished or tampered file is never loaded.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ks_agent_narrator import bus, env, paths

RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"


@dataclass(frozen=True)
class ModelFile:
    name: str
    size: int
    sha256: str

    @property
    def url(self) -> str:
        base = os.environ.get("KS_AGENT_NARRATOR_KOKORO_RELEASE") or RELEASE  # tests point this at nowhere
        return f"{base.rstrip('/')}/{self.name}"


MODEL = ModelFile("kokoro-v1.0.onnx", 325_532_387, "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5")
VOICES = ModelFile("voices-v1.0.bin", 28_214_398, "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d")
FILES = (MODEL, VOICES)
TOTAL = sum(f.size for f in FILES)
LOCK_STALE = 15 * 60.0  # a lock untouched this long belongs to a dead download


def model_dir() -> Path:
    override = os.environ.get("KS_AGENT_NARRATOR_KOKORO_DIR")
    return Path(override).expanduser() if override else paths.cache_dir() / "kokoro"


def path(f: ModelFile) -> Path:
    return model_dir() / f.name


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _verified_file() -> Path:
    return model_dir() / ".verified.json"


def ready() -> bool:
    """Both files are present and match their hashes. The hash is checked
    once per file version and remembered by size and mtime."""
    try:
        marks = json.loads(_verified_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marks = {}
    changed = False
    for f in FILES:
        p = path(f)
        try:
            st = p.stat()
        except OSError:
            return False
        if st.st_size != f.size:
            return False
        stamp = f"{st.st_size}:{st.st_mtime_ns}"
        if marks.get(f.name) != stamp:
            if _sha256(p) != f.sha256:
                return False
            marks[f.name] = stamp
            changed = True
    if changed:
        try:
            _verified_file().write_text(json.dumps(marks), encoding="utf-8")
        except OSError:
            pass
    return True


# ─── Download ───────────────────────────────────────────────────────────────


def _lock_file() -> Path:
    return model_dir() / ".download.lock"


def _part(f: ModelFile) -> Path:
    return model_dir() / f"{f.name}.part"


_state_lock = threading.Lock()
_thread: threading.Thread | None = None
_error: str | None = None


def downloaded_bytes() -> int:
    total = 0
    for f in FILES:
        if path(f).exists():
            total += f.size
        else:
            try:
                total += _part(f).stat().st_size
            except OSError:
                pass
    return total


def progress() -> str:
    pct = int(100 * downloaded_bytes() / TOTAL)
    return f"{pct}% of {TOTAL // 1_000_000} MB"


def _take_lock() -> bool:
    """True if this process may download. A lock left by a dead process, or
    one that hasn't moved in LOCK_STALE, is taken over."""
    lock = _lock_file()
    paths.ensure_dir(lock.parent)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            pid = int(lock.read_text().strip() or 0)
            age = time.time() - max([lock.stat().st_mtime,
                                     *(_part(f).stat().st_mtime for f in FILES if _part(f).exists())])
        except (OSError, ValueError):
            pid, age = 0, LOCK_STALE + 1
        if pid == os.getpid():
            return True
        if bus.pid_alive(pid) and age < LOCK_STALE:
            return False
        try:
            lock.unlink()
        except OSError:
            pass
        return _take_lock()
    with os.fdopen(fd, "w") as fh:
        fh.write(str(os.getpid()))
    return True


def _fetch(f: ModelFile) -> None:
    import httpx

    final, part = path(f), _part(f)
    if final.exists() and final.stat().st_size == f.size and _sha256(final) == f.sha256:
        return
    h = hashlib.sha256()
    have = part.stat().st_size if part.exists() else 0
    if have > f.size:
        part.unlink()
        have = 0
    if have:
        with open(part, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
    headers = {"Range": f"bytes={have}-"} if have else {}
    with httpx.stream("GET", f.url, headers=headers, follow_redirects=True,
                      timeout=httpx.Timeout(60.0, connect=15.0)) as r:
        if r.status_code == 200 and have:  # the server ignored the range: start over
            have, h = 0, hashlib.sha256()
            mode = "wb"
        elif r.status_code in (200, 206):
            mode = "ab" if have else "wb"
        else:
            raise RuntimeError(f"GitHub returned HTTP {r.status_code} for {f.name}")
        with open(part, mode) as out:
            for chunk in r.iter_bytes(1 << 16):
                out.write(chunk)
                h.update(chunk)
    if part.stat().st_size != f.size or h.hexdigest() != f.sha256:
        part.unlink()
        raise RuntimeError(f"{f.name} didn't match its expected checksum, so it was discarded")
    os.replace(part, final)


def _run() -> None:
    global _error
    try:
        for f in FILES:
            _fetch(f)
        ready()
        env.log("kokoro model files downloaded")
    except Exception as e:  # reported by the next preflight
        _error = f"{type(e).__name__}: {e}" if not isinstance(e, RuntimeError) else str(e)
        env.log(f"kokoro download failed: {_error}")
    finally:
        try:
            _lock_file().unlink()
        except OSError:
            pass


def start_download() -> str:
    """Start the download in the background if nobody is downloading.
    Returns "started", "running" (here or in another narrator) or "unavailable"
    (httpx is missing)."""
    global _thread, _error
    try:
        import httpx  # noqa: F401
    except ImportError:
        return "unavailable"
    with _state_lock:
        if _thread is not None and _thread.is_alive():
            return "running"
        if not _take_lock():
            return "running"
        _error = None
        _thread = threading.Thread(target=_run, name="ks-agent-narrator-kokoro-download", daemon=True)
        _thread.start()
        return "started"


def last_error() -> str | None:
    with _state_lock:
        return _error


def download_blocking(report=None, interval: float = 2.0) -> None:
    """Download in this process and wait, for `ks-agent-narrate kokoro download`."""
    state = start_download()
    if state == "unavailable":
        raise RuntimeError("httpx is missing; install ks-agent-narrator with the kokoro extra.")
    while True:
        if report:
            report(progress())
        mine = _thread is not None and _thread.is_alive()
        if not mine and not _lock_file().exists():  # ours finished, or another narrator's did
            break
        time.sleep(interval)
    if last_error():
        raise RuntimeError(last_error())
    if not ready():
        raise RuntimeError("the model files are incomplete; try again")
