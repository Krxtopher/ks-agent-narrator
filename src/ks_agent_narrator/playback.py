"""Playing lines: the audio player, one line's turn in the queue, and the
background Speaker that MCP servers use so tool calls return at once.

Playback runs inside the calling process (on a thread for the server). Only
the audio player is a child process, and its pid is recorded in the queue so
any narrator's stop can end it without touching the server itself.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from ks_agent_narrator import bus, env
from ks_agent_narrator.engines.base import PCM, AudioStream, Engine, EngineError, Voice
from ks_agent_narrator.tags import prepare

PLAYER_EXIT_TIMEOUT = 60.0


class PlaybackError(Exception):
    pass


NO_PLAYER = ("No audio player (mpv or ffplay) was found, so nothing would be heard. Install mpv "
             "(on macOS: `brew install mpv`), or add its folder to PATH in this MCP server's \"env\".")


def player_kind(base: list[str]) -> str:
    """"mpv", "ffplay", or "custom" (KS_AGENT_NARRATOR_PLAYER, which reads stdin)."""
    exe = Path(base[0]).name.lower().removesuffix(".exe").removesuffix(".com")
    return exe if exe in ("mpv", "ffplay") else "custom"


def player_command(base: list[str], stream: AudioStream, gain_db: float = 0.0) -> list[str]:
    """The full player command for streamed audio on stdin. Raw PCM gets the
    player's raw-audio flags; a custom player gets a WAV header instead."""
    kind = player_kind(base)
    gain = f"volume={gain_db:.1f}dB" if gain_db else None
    raw = stream.format == PCM
    rate, ch = int(stream.sample_rate or 24000), int(stream.channels or 1)
    if kind == "mpv":
        layout = {1: "mono", 2: "stereo"}.get(ch, str(ch))
        fmt = ["--demuxer=rawaudio", "--demuxer-rawaudio-format=s16le", f"--demuxer-rawaudio-rate={rate}",
               f"--demuxer-rawaudio-channels={layout}"] if raw else []
        return [*base, "--no-terminal", "--no-video", "--demuxer-max-bytes=512KiB", "--audio-buffer=1",
                *fmt, *([f"--af=lavfi=[{gain}]"] if gain else []), "-"]
    if kind == "ffplay":
        layout = {1: "mono", 2: "stereo"}.get(ch, f"{ch}c")
        fmt = ["-f", "s16le", "-ar", str(rate), "-ch_layout", layout] if raw else []
        return [*base, "-nodisp", "-autoexit", "-loglevel", "error", *(["-af", gain] if gain else []),
                *fmt, "-i", "pipe:0"]
    return list(base)


def play(stream: AudioStream, gain_db: float, *, on_start: Callable[[int], bool],
         cancelled: Callable[[], bool]) -> None:
    """Pipe a stream into the player. on_start(pid) returns False to cancel
    before any audio plays; cancelled() is checked between chunks."""
    base = env.find_player()
    if base is None:
        raise PlaybackError(NO_PLAYER)
    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(player_command(base, stream, gain_db), stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, stderr=err)
        except OSError as e:
            raise PlaybackError(f"Couldn't start the audio player {base[0]}: {e}") from None
        stopped = not on_start(proc.pid)
        try:
            if not stopped and stream.format == PCM and player_kind(base) == "custom":
                from ks_agent_narrator.audio import wav_header

                proc.stdin.write(wav_header(int(stream.sample_rate or 24000), int(stream.channels or 1)))
            if not stopped:
                for chunk in stream.chunks:
                    if cancelled():
                        stopped = True
                        break
                    if chunk:
                        proc.stdin.write(chunk)
                        proc.stdin.flush()
        except (BrokenPipeError, OSError):
            stopped = stopped or cancelled()
            if not stopped and proc.poll() is None:
                raise
        finally:
            close = getattr(stream.chunks, "close", None)
            if close:
                close()
            try:
                proc.stdin.close()
            except OSError:
                pass
            if stopped:
                proc.terminate()
            try:
                proc.wait(timeout=PLAYER_EXIT_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if stopped or cancelled():
            return
        if proc.returncode not in (0, -signal.SIGTERM):
            err.seek(0)
            detail = err.read().decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
            raise PlaybackError(f"The audio player exited with code {proc.returncode}. {detail[0]}".strip())


class Job(Protocol):
    """Something the Speaker plays: a line or a cold open."""

    entry_id: str
    text: str

    def run(self) -> bool: ...


@dataclass
class Line:
    entry_id: str
    text: str
    engine: Engine
    voice: Voice
    settings: dict

    def run(self) -> bool:
        return speak_line(self)


def speak_line(line: Line) -> bool:
    """Wait for the line's turn, then synthesize and play it. Returns False
    if it was skipped (stale, or the queue was cleared). Raises EngineError
    or PlaybackError on failure."""
    with bus.turn(line.entry_id) as t:
        if t.skip:
            return False
        text = prepare(t.prefix(line.text), line.engine.tag_support(line.settings))
        if not text:
            return False
        stream = line.engine.synthesize(text, line.voice, line.settings)
        play(stream, line.voice.gain_db,
             on_start=lambda pid: bus.set_player(line.entry_id, pid),
             cancelled=lambda: not bus.exists(line.entry_id))
    return True


def _excerpt(text: str, words: int = 8) -> str:
    parts = text.split()
    return " ".join(parts[:words]) + (" ..." if len(parts) > words else "")


class Speaker:
    """Plays queued lines on one background thread and keeps their failures
    until the next tool call collects them."""

    def __init__(self) -> None:
        self._lines: deque[Job] = deque()
        self._failures: deque[str] = deque(maxlen=20)
        self._cond = threading.Condition()
        self._busy = False
        self._thread: threading.Thread | None = None

    def submit(self, line: Job) -> None:
        with self._cond:
            self._lines.append(line)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="ks-agent-narrator-playback", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._lines:
                    self._busy = False
                    self._cond.notify_all()
                    self._cond.wait()
                line = self._lines.popleft()
                self._busy = True
            try:
                line.run()
            except (EngineError, PlaybackError) as e:
                self._fail(line, str(e))
            except Exception as e:  # never let the thread die silently
                env.log(f"playback crashed: {e!r}")
                self._fail(line, f"{type(e).__name__}: {e}")

    def _fail(self, line: Job, why: str) -> None:
        env.log(f"line failed: {why}")
        with self._cond:
            self._failures.append(f"The line \"{_excerpt(line.text)}\" wasn't heard: {why}")

    def failures(self) -> list[str]:
        """Failures since the last call, oldest first."""
        with self._cond:
            out = list(self._failures)
            self._failures.clear()
        return out

    def idle(self) -> bool:
        with self._cond:
            return not self._lines and not self._busy

    def drain(self, timeout: float) -> bool:
        """Wait until every submitted line has played. False on timeout."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._lines or self._busy:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
        return True


def spawn_detached(args: list[str]) -> int:
    """Run `python -m ks_agent_narrator <args>` detached, for `ks-agent-narrate say --background`."""
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen([sys.executable, "-m", "ks_agent_narrator", *args], env=dict(os.environ), **kwargs).pid
