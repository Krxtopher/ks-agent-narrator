"""Uninstall, against temp copies of every client's config.

HOME points at a temp folder, the Keychain is the fake one, and uv is a fake
that logs what it was asked, so nothing real is read, changed or removed.
Every run passes the fake uv, because a real one is usually on the machine.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import isolated_env
from test_setup import ALL, DEV_COMMAND, SECRET, home, run_cli, seed_home  # noqa: F401 (home is a fixture)

from ks_agent_narrator import paths
from ks_agent_narrator.setup import clients as cl

SCRIPT = paths.data_dir() / "skill" / "ks-agent-narrator" / "scripts" / "uninstall.py"

FAKE_UV = """#!{python}
import json, os, sys
with open(os.environ["FAKE_UV_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["tool", "list"]:
    print(os.environ.get("FAKE_UV_TOOLS", ""))
if os.environ.get("FAKE_UV_FAIL") and os.environ["FAKE_UV_FAIL"] in sys.argv[1:]:
    print("error: something went wrong", file=sys.stderr)
    sys.exit(2)
"""


def fake_uv(tmp: Path, tools: str = "ks-agent-narrator v0.1.0\n- ks-agent-narrate") -> dict[str, str]:
    path = tmp / "fake-uv"
    path.write_text(FAKE_UV.format(python=sys.executable))
    path.chmod(0o755)
    return {"KS_AGENT_NARRATOR_UV": str(path), "FAKE_UV_LOG": str(tmp / "uv.jsonl"), "FAKE_UV_TOOLS": tools}


def uv_calls(tmp: Path) -> list[list[str]]:
    log = tmp / "uv.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def set_up(tmp: Path) -> tuple[Path, dict[str, Path]]:
    """Everything setup leaves behind, for every app, plus a stored key."""
    home = tmp / "home"
    files = seed_home(home)
    r = run_cli(tmp, home, "setup", "--yes", "--command", DEV_COMMAND, "--engines", "fake", "--clients", ALL,
                "--no-speak")
    assert r.returncode == 0, r.stdout + r.stderr
    # A stored key, as setup leaves it (without a live ElevenLabs check).
    (tmp / "keychain.json").write_text(json.dumps({"ks-agent-narrator/ELEVENLABS_API_KEY": SECRET}))
    (tmp / "cache" / "kokoro").mkdir(parents=True, exist_ok=True)
    (tmp / "cache" / "kokoro" / "model.onnx").write_text("weights")
    return home, files


def run_script(tmp: Path, home: Path, script: Path, *args: str, extra: dict | None = None):
    """The skill's copy of the script, the way an agent runs it: plain Python, no package."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), **isolated_env(tmp), **(extra or {})}
    env.pop("PYTHONPATH")  # prove it needs nothing from the package
    return subprocess.run(["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()), sys.executable, "-I",
                           str(script), *args], capture_output=True, text=True, timeout=60, cwd=tmp)


def keychain(tmp: Path) -> dict:
    path = tmp / "keychain.json"
    return json.loads(path.read_text()) if path.exists() else {}


def snapshot(*roots: Path) -> dict[str, str]:
    return {str(p): p.read_text(errors="replace") for root in roots if root.exists()
            for p in root.rglob("*") if p.is_file()}


def test_script_knows_the_same_apps_as_setup(home):
    spec = importlib.util.spec_from_file_location("uninstall_script", SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert [c.key for c in script.CLIENTS] == [c.key for c in cl.CLIENTS]
    for mine, theirs in zip(script.CLIENTS, cl.CLIENTS):
        assert (mine.label, mine.kind, mine.restart) == (theirs.label, theirs.kind, theirs.restart)
        assert mine.config_path() == theirs.config_path() and mine.skill_dir() == theirs.skill_dir()
    assert (script.SERVER_NAME, script.MANAGED_MARK) == (cl.SERVER_NAME, cl.MANAGED_MARK)
    assert script.config_dir() == paths.config_dir() and script.cache_dir() == paths.cache_dir()


def test_dry_run_lists_everything_and_changes_nothing(tmp_path):
    home, _ = set_up(tmp_path)
    extra = fake_uv(tmp_path)
    before = snapshot(home, tmp_path / "config", tmp_path / "cache")
    r = run_cli(tmp_path, home, "uninstall", "--dry-run", extra=extra)
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    for label in ("Claude Code", "Claude Desktop", "Kiro", "Codex", "Cursor"):
        assert f"take the narrator out of {label}" in out
    assert "remove Claude Code's narrator skill" in out
    assert "delete the ElevenLabs key from the macOS Keychain" in out
    assert "delete your settings" in out and "delete the cache, including Kokoro's voice model" in out
    assert "remove the ks-agent-narrate command" in out and "Nothing was changed" in out
    assert "uv cache clean ks-agent-narrator" in out  # offered, never run
    assert snapshot(home, tmp_path / "config", tmp_path / "cache") == before
    assert keychain(tmp_path)
    assert uv_calls(tmp_path) == [["tool", "list"]]  # looked, didn't touch
    assert SECRET not in out + r.stderr


@pytest.mark.parametrize("how", ["command", "skill"])
def test_uninstall_removes_everything_setup_added_and_nothing_else(tmp_path, how):
    home, files = set_up(tmp_path)
    (home / ".kiro" / "skills" / "ks-agent-narrator" / "notes.md").write_text("mine")  # a file setup didn't write
    extra = fake_uv(tmp_path)
    if how == "command":
        r = run_cli(tmp_path, home, "uninstall", "--yes", extra=extra)
    else:  # the copy in Claude Code's skill, which deletes itself along the way
        r = run_script(tmp_path, home, home / ".claude" / "skills" / "ks-agent-narrator" / "scripts" / "uninstall.py",
                       "--yes", extra=extra)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Done. Agent Narrator is uninstalled." in r.stdout and "Restart these apps" in r.stdout

    code = json.loads(files["claude-code"].read_text())
    assert "ks-agent-narrator" not in code["mcpServers"] and "other" in code["mcpServers"]
    assert code["numStartups"] == 7
    assert json.loads(files["claude-desktop"].read_text()) == {"preferences": {"theme": "dark"}, "mcpServers": {}}
    assert "builder" in json.loads(files["kiro"].read_text())["mcpServers"]
    codex = files["codex"].read_text()
    assert "ks-agent-narrator" not in codex and "[mcp_servers.other]" in codex and "[profiles.fast]" in codex
    assert codex.startswith("# my codex settings")
    assert list(files["claude-code"].parent.glob(".claude.json.ks-agent-narrator-backup-*"))

    assert not (home / ".claude" / "skills" / "ks-agent-narrator").exists()
    assert (home / ".claude" / "skills").is_dir()
    kiro_skill = home / ".kiro" / "skills" / "ks-agent-narrator"
    assert (kiro_skill / "notes.md").read_text() == "mine"
    assert not (kiro_skill / "SKILL.md").exists() and not (kiro_skill / "scripts").exists()

    assert keychain(tmp_path) == {}
    assert not (tmp_path / "config").exists() and not (tmp_path / "cache").exists()
    assert uv_calls(tmp_path)[-1] == ["tool", "uninstall", "ks-agent-narrator"]  # last of all
    assert ["cache", "clean", "ks-agent-narrator"] not in uv_calls(tmp_path)  # it waits on running apps

    # Running it again finds no app left to change.
    r = run_cli(tmp_path, home, "uninstall", "--dry-run", "--keep-command", extra=extra)
    assert r.returncode == 0 and "take the narrator out of" not in r.stdout and "skill" not in r.stdout


def test_keeps_what_it_should(tmp_path):
    home, files = set_up(tmp_path)
    personality = tmp_path / "config" / "personalities" / "pirate"
    personality.mkdir(parents=True)
    (personality / "personality.md").write_text("Arr.\n")
    foreign = home / ".cursor" / "skills" / "ks-agent-narrator" / "SKILL.md"
    foreign.write_text("someone else's skill\n")

    r = run_cli(tmp_path, home, "uninstall", "--yes", "--clients", "kiro", "--keep-key", "--keep-command",
                extra=fake_uv(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "the pirate personality" in r.stdout and "Kept your settings" in r.stdout
    assert (personality / "personality.md").exists() and not (tmp_path / "cache").exists()
    assert keychain(tmp_path) and "Kept your ElevenLabs key" in r.stdout
    assert "ks-agent-narrator" not in json.loads(files["kiro"].read_text())["mcpServers"]
    assert "ks-agent-narrator" in json.loads(files["claude-code"].read_text())["mcpServers"]  # not chosen
    assert foreign.read_text() == "someone else's skill\n"
    assert ["tool", "uninstall", "ks-agent-narrator"] not in uv_calls(tmp_path)

    r = run_cli(tmp_path, home, "uninstall", "--yes", "--clients", "cursor", "--settings", "remove",
                "--keep-command", extra=fake_uv(tmp_path))
    assert "because setup didn't write it" in r.stdout
    assert foreign.exists() and not (tmp_path / "config").exists()


def test_key_in_credentials_file_is_removed_when_settings_stay(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "config").mkdir()
    cred = tmp_path / "config" / "credentials"
    cred.write_text(f"ELEVENLABS_API_KEY={SECRET}\n")
    r = run_cli(tmp_path, home, "uninstall", "--yes", "--settings", "keep", "--keep-command",
                extra=fake_uv(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    assert not cred.exists() and (tmp_path / "config" / "config.yaml").exists()
    assert SECRET not in r.stdout + r.stderr


def test_a_failed_step_is_reported_and_the_rest_still_runs(tmp_path):
    home, files = set_up(tmp_path)
    extra = {**fake_uv(tmp_path), "FAKE_UV_FAIL": "uninstall"}
    r = run_cli(tmp_path, home, "uninstall", "--yes", extra=extra)
    assert r.returncode == 1
    assert "✗ Couldn't remove the ks-agent-narrate command: error: something went wrong" in r.stdout
    assert "Not quite done" in r.stdout
    assert "ks-agent-narrator" not in json.loads(files["kiro"].read_text())["mcpServers"]
    assert not (tmp_path / "config").exists()


def test_broken_app_settings_are_left_alone(tmp_path):
    home, files = set_up(tmp_path)
    files["kiro"].write_text("{ not json")
    r = run_cli(tmp_path, home, "uninstall", "--yes", "--keep-command", extra=fake_uv(tmp_path))
    assert r.returncode == 0, r.stdout
    assert "Kiro: left alone, because" in r.stdout and files["kiro"].read_text() == "{ not json"


def test_unknown_app(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    r = run_cli(tmp_path, home, "uninstall", "--clients", "notepad", "--dry-run", extra=fake_uv(tmp_path))
    assert r.returncode == 2 and "Unknown app 'notepad'" in r.stdout
