import subprocess
import sys

from conftest import isolated_env, played, wait_for


def run(tmp, *args, extra=None):
    env = {"PATH": "/usr/bin:/bin", **isolated_env(tmp), **(extra or {})}
    return subprocess.run(["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()),
                           sys.executable, "-m", "ks_agent_narrator", *args],
                          capture_output=True, text=True, timeout=30)


def test_say_foreground_and_session_voice(tmp_path):
    r = run(tmp_path, "say", "--session", "s1", "--voice", "anna", "Hello.")
    assert r.returncode == 0, r.stderr
    r = run(tmp_path, "say", "--session", "s1", "Again.", "--final")
    assert r.returncode == 0, r.stderr
    assert played(tmp_path) == ["anna|Hello.", "anna|Again."]


def test_say_background_and_its_failures(tmp_path):
    r = run(tmp_path, "say", "-b", "--session", "s2", "In the background.")
    assert r.returncode == 0, r.stderr
    wait_for(lambda: played(tmp_path))
    assert played(tmp_path)[0].endswith("|In the background.")
    assert run(tmp_path, "say", "-b", "--session", "s2", "please FAIL").returncode == 0
    wait_for(lambda: list((tmp_path / "cache").glob("failures-s2.log")))
    r = run(tmp_path, "say", "--session", "s2", "Next.")
    assert r.returncode == 0 and "earlier background lines failed" in r.stderr


def test_exit_codes(tmp_path):
    assert run(tmp_path, "say").returncode == 2
    r = run(tmp_path, "say", "FAIL here")
    assert r.returncode == 1 and "fake engine refused" in r.stderr
    r = run(tmp_path, "say", "hi", extra={"FAKE_ENGINE_BROKEN": "1"})
    assert r.returncode == 1 and "broken" in r.stderr
    r = run(tmp_path, "stop")
    assert r.returncode == 0 and "Stopped" in r.stdout
