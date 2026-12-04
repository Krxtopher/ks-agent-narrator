"""Drives the real server over stdio, under the bare environment desktop apps give it."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

import pytest
from conftest import isolated_env, played, wait_for

BARE = {"PATH": "/usr/bin:/bin"}


class Client:
    def __init__(self, env: dict[str, str]):
        self.proc = subprocess.Popen(
            ["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()), sys.executable, "-m", "ks_agent_narrator", "mcp"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.next_id = 0

    def send(self, method: str, params: dict | None = None, notify: bool = False):
        msg = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not notify:
            self.next_id += 1
            msg["id"] = self.next_id
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        return None if notify else json.loads(self.proc.stdout.readline())

    def call(self, tool: str, **args) -> tuple[str, bool]:
        r = self.send("tools/call", {"name": tool, "arguments": args})["result"]
        return r["content"][0]["text"], r["isError"]

    def close(self) -> int:
        self.proc.stdin.close()
        return self.proc.wait(timeout=30)


@pytest.fixture
def client(tmp_path):
    c = Client({**BARE, **isolated_env(tmp_path)})
    c.send("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "pytest"}, "capabilities": {}})
    c.send("notifications/initialized", notify=True)
    yield c
    if c.proc.poll() is None:
        c.proc.kill()


def test_protocol_basics(client):
    names = [t["name"] for t in client.send("tools/list")["result"]["tools"]]
    assert names == ["narrator_start", "narrator_speak", "narrator_cold_open", "narrator_set_voice", "narrator_voices", "narrator_stop"]
    assert client.send("ping")["result"] == {}
    assert client.send("nope")["error"]["code"] == -32601
    assert client.send("tools/call", {"name": "nope", "arguments": {}})["error"]["code"] == -32602
    client.proc.stdin.write("not json\n")
    client.proc.stdin.flush()
    assert json.loads(client.proc.stdout.readline())["error"]["code"] == -32700
    text, err = client.call("narrator_speak", message="hi")
    assert err and "narrator_start first" in text


def test_narrates_and_reports_background_failures(client, tmp_path):
    text, err = client.call("narrator_start", name="the test agent", greeting="Hello there.")
    assert not err, text
    assert "greeting: already spoken" in text and "Fake steering." in text
    assert client.call("narrator_speak", message="please FAIL")[0] == "Queued."
    wait_for(lambda: len(played(tmp_path)) >= 1)
    time.sleep(0.5)
    text, err = client.call("narrator_speak", message="Done.", final=True)
    assert not err and "wasn't heard" in text and "fake engine refused" in text
    voices, _ = client.call("narrator_voices")
    assert "Bert Lee (male, american)" in voices and "* " in voices
    text, err = client.call("narrator_set_voice", voice="Cleo", message="How's this?")
    assert not err and "Cleo" in text
    assert client.close() == 0  # drains queued lines before exiting
    lines = [p.split("|", 1)[1] for p in played(tmp_path)]
    assert lines == ["Hello there.", "Done.", "How's this?"]
    assert played(tmp_path)[-1].startswith("cleo|")


def test_setup_problems_stop_narration(tmp_path):
    env = {**BARE, **isolated_env(tmp_path), "FAKE_ENGINE_BROKEN": "1"}
    c = Client(env)
    c.send("initialize", {"protocolVersion": "2025-06-18"})
    text, err = c.call("narrator_start")
    assert err and "don't narrate" in text and "Unset FAKE_ENGINE_BROKEN" in text
    text, err = c.call("narrator_speak", message="hi")
    assert err
    c.close()


def test_missing_player_is_caught_up_front(tmp_path):
    env = {**BARE, **isolated_env(tmp_path)}
    del env["KS_AGENT_NARRATOR_PLAYER"]
    c = Client(env)
    c.send("initialize", {})
    text, err = c.call("narrator_start")
    if shutil.which("mpv", path=env["PATH"]) or shutil.which("ffplay", path=env["PATH"]):
        pytest.skip("a player is on the bare PATH")
    # Shell borrowing is off in tests, and Homebrew is in EXTRA_PATH_DIRS, so a
    # Homebrew mpv would still be found: accept either outcome, but no silence.
    assert (err and "No audio player" in text) or (not err)
    c.close()


def test_elevenlabs_without_key_gives_setup_steps(tmp_path):
    env = {**BARE, **isolated_env(tmp_path)}
    c = Client(env)
    c.send("initialize", {})
    text, err = c.call("narrator_start", engine="elevenlabs")
    assert err and "No ElevenLabs API key" in text and "Never ask them to paste" in text and "doctor" in text
    c.close()


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("mpv"), reason="needs macOS with mpv installed")
def test_login_shell_borrowing_finds_the_player():
    out = subprocess.run(
        ["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "HOME=" + str(__import__("pathlib").Path.home()),
         "SHELL=/bin/zsh", sys.executable, "-c",
         "from ks_agent_narrator import env; env.borrow_login_env(); print(env.find_player())"],
        capture_output=True, text=True, timeout=30)
    assert "mpv" in out.stdout or "ffplay" in out.stdout, out.stderr


def test_cold_open_over_stdio(tmp_path):
    from conftest import add_cold_open_personality

    env = {**BARE, **isolated_env(tmp_path)}
    add_cold_open_personality(tmp_path / "config")
    (tmp_path / "config" / "config.yaml").write_text("engine: fakepcm\npersonality: radio\n")
    c = Client(env)
    c.send("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-code"}})
    text, err = c.call("narrator_start", name="the radio agent")
    assert not err and "cold_open: available" in text
    text, err = c.call("narrator_cold_open", teaser="Today, on our program.", workspace="repo")
    assert not err and "Cold open queued" in text
    c.call("narrator_speak", message="Back to work.", final=True)
    assert c.close() == 0
    log = [json.loads(line) for line in (tmp_path / "played.jsonl").read_text().splitlines()]
    assert len(log) == 2 and log[0]["head"] == "RIFF" and log[0]["bytes"] > 44100 * 4  # over a second of stereo


def test_cold_open_needs_one(client):
    client.call("narrator_start")
    text, err = client.call("narrator_cold_open", teaser="Hi.")
    assert err and "has no cold open" in text


def test_voices_of_another_engine(client):
    client.call("narrator_start")
    text, err = client.call("narrator_voices", engine="kokoro")
    assert not err and "kokoro voices" in text and "Emma (female, british)" in text
    text, err = client.call("narrator_voices")
    assert "fake voices" in text and "+ " in text


def test_a_download_in_progress_asks_to_retry(tmp_path):
    env = {**BARE, **isolated_env(tmp_path), "FAKE_ENGINE_PENDING": "1"}
    c = Client(env)
    c.send("initialize", {})
    text, err = c.call("narrator_start", engine="fakepcm")
    assert err and "getting ready" in text and "call narrator_start again" in text and "don't narrate" not in text
    c.close()


def test_every_engine_starts_or_explains_itself(tmp_path):
    """Real engines under the bare environment: each either starts or gives
    setup steps, never a crash."""
    for engine in ("kokoro", "polly", "elevenlabs"):
        env = {**BARE, **isolated_env(tmp_path), "KS_AGENT_NARRATOR_KOKORO_DIR": str(tmp_path / "no-kokoro"),
               "KS_AGENT_NARRATOR_KOKORO_RELEASE": "http://127.0.0.1:9/nowhere"}
        c = Client(env)
        c.send("initialize", {})
        text, err = c.call("narrator_start", engine=engine)
        assert ("The narrator is ready." in text) if not err else ("1. " in text), (engine, text)
        assert "Traceback" not in text and "Error:" not in text[:20]
        c.close()
