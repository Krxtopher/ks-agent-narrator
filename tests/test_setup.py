"""Setup and doctor, against temp copies of every client's config.

HOME points at a temp folder for every test here, so the user's real app
configs, skills and Keychain are never read or written.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import isolated_env, played

from ks_agent_narrator import credentials
from ks_agent_narrator.setup import checks as ck
from ks_agent_narrator.setup import clients as cl
from ks_agent_narrator.setup.source import ServerCommand, requirement, uvx_command

DEV_COMMAND = f"{sys.executable} -m ks_agent_narrator"
SECRET = "sk_test_0123456789abcdef"


def seed_home(home: Path) -> dict[str, Path]:
    """Configs as each app might have them: other servers, other settings, an
    old ks-agent-narrator entry with its own env, and a Codex file with comments."""
    support = home / "Library" / "Application Support" if sys.platform == "darwin" else home / ".config"
    files = {
        "claude-code": home / ".claude.json",
        "claude-desktop": support / "Claude" / "claude_desktop_config.json",
        "kiro": home / ".kiro" / "settings" / "mcp.json",
        "cursor": home / ".cursor" / "mcp.json",
        "codex": home / ".codex" / "config.toml",
    }
    for p in files.values():
        p.parent.mkdir(parents=True, exist_ok=True)
    files["claude-code"].write_text(json.dumps({
        "numStartups": 7, "projects": {"/x": {"allowedTools": []}},
        "mcpServers": {"other": {"type": "stdio", "command": "other-mcp", "args": []},
                       "ks-agent-narrator": {"type": "stdio", "command": "/old/uvx", "args": ["old"],
                                       "env": {"ELEVENLABS_API_KEY": "kept-by-setup"}}}}))
    files["claude-desktop"].write_text(json.dumps({"preferences": {"theme": "dark"}}))
    files["kiro"].write_text(json.dumps({"mcpServers": {"builder": {"command": "b", "disabled": False}}}))
    files["codex"].write_text(
        '# my codex settings\nmodel = "gpt-5"\n\n[mcp_servers.other]\ncommand = "other"\n\n'
        '[mcp_servers.ks-agent-narrator]\ncommand = "/old/uvx"\nargs = ["old"]\n\n'
        '[mcp_servers.ks-agent-narrator.env]\nAWS_PROFILE = "work"\n\n[profiles.fast]\nmodel = "o4"\n')
    (home / ".claude" / "skills").mkdir(parents=True)
    os.chmod(files["claude-code"], 0o600)
    return files


@pytest.fixture
def home(iso, monkeypatch):
    h = iso / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "AWS_PROFILE", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.delenv(var, raising=False)
    return h


def cmd() -> ServerCommand:
    return ServerCommand(DEV_COMMAND.split())


# ─── Registration ───────────────────────────────────────────────────────────


def test_register_json_clients_keeps_everything_else(home):
    files = seed_home(home)
    for key in ("claude-code", "claude-desktop", "kiro", "cursor"):
        change = cl.register(cl.by_key(key), cmd())
        assert change.changed and change.path == files[key]
    code = json.loads(files["claude-code"].read_text())
    assert code["numStartups"] == 7 and "other" in code["mcpServers"]
    entry = code["mcpServers"]["ks-agent-narrator"]
    assert entry == {"type": "stdio", "command": sys.executable, "args": ["-m", "ks_agent_narrator", "mcp"],
                     "env": {"ELEVENLABS_API_KEY": "kept-by-setup"}}
    assert stat.S_IMODE(files["claude-code"].stat().st_mode) == 0o600
    desktop = json.loads(files["claude-desktop"].read_text())
    assert desktop["preferences"] == {"theme": "dark"} and "type" not in desktop["mcpServers"]["ks-agent-narrator"]
    assert "builder" in json.loads(files["kiro"].read_text())["mcpServers"]
    assert json.loads(files["cursor"].read_text())["mcpServers"]["ks-agent-narrator"]["command"] == sys.executable
    # A backup of every file that existed, and none for the new one.
    assert len(list(files["claude-code"].parent.glob(".claude.json.ks-agent-narrator-backup-*"))) == 1
    assert not list(files["cursor"].parent.glob("*.ks-agent-narrator-backup-*"))
    # Running again changes nothing and makes no new backups.
    for key in ("claude-code", "claude-desktop", "kiro", "cursor"):
        assert not cl.register(cl.by_key(key), cmd()).changed
    assert len(list(files["claude-code"].parent.glob(".claude.json.ks-agent-narrator-backup-*"))) == 1


def test_register_codex_toml(home):
    files = seed_home(home)
    change = cl.register(cl.by_key("codex"), cmd())
    assert change.changed and change.backup
    text = files["codex"].read_text()
    assert text.startswith("# my codex settings\nmodel = \"gpt-5\"")
    assert "[profiles.fast]" in text and "[mcp_servers.other]" in text and "/old/uvx" not in text
    try:
        import tomllib
    except ImportError:
        pytest.skip("needs Python 3.11+ to parse TOML")
    data = tomllib.loads(text)
    assert data["mcp_servers"]["ks-agent-narrator"] == {"command": sys.executable, "args": ["-m", "ks_agent_narrator", "mcp"],
                                                  "env": {"AWS_PROFILE": "work"}}
    assert data["profiles"]["fast"]["model"] == "o4"
    assert not cl.register(cl.by_key("codex"), cmd()).changed


def test_broken_config_is_left_alone(home):
    files = seed_home(home)
    files["kiro"].write_text("{ not json")
    with pytest.raises(cl.ConfigFileError, match="isn't valid JSON"):
        cl.register(cl.by_key("kiro"), cmd())
    assert files["kiro"].read_text() == "{ not json"


def test_dry_run_writes_nothing(home):
    files = seed_home(home)
    snapshot = lambda: {str(p): p.read_text() for p in home.rglob("*") if p.is_file()}
    before = snapshot()
    for key in files:
        assert cl.register(cl.by_key(key), cmd(), dry_run=True).changed
    assert snapshot() == before


def test_quick_gets_a_paste_block(home):
    change = cl.register(cl.by_key("quick"), cmd())
    assert not change.changed and json.loads(change.message)["mcpServers"]["ks-agent-narrator"]["command"] == sys.executable


def test_uvx_command_and_requirement():
    c = uvx_command("/opt/homebrew/bin/uvx", "git+file:///repo@main", ["polly", "kokoro"])
    assert c.mcp() == ("/opt/homebrew/bin/uvx",
                       ["--python", "3.12", "--from", "ks-agent-narrator[kokoro,polly] @ git+file:///repo@main",
                        "ks-agent-narrator", "mcp"])
    assert requirement(None, []) == "ks-agent-narrator"
    assert requirement("ks-agent-narrator[x] @ git+https://h/r", ["polly"]) == "ks-agent-narrator[polly] @ git+https://h/r"


# ─── The trigger skill ──────────────────────────────────────────────────────


def test_skill_install_states(home):
    code = cl.by_key("claude-code")
    assert cl.by_key("claude-desktop").skill_dir() is None
    assert code.skill_dir() == home / ".claude" / "skills" / "ks-agent-narrator"
    assert cl.install_skill(code, "ks-agent-narrate doctor") == "installed"
    text = (code.skill_dir() / "SKILL.md").read_text()
    assert "name: ks-agent-narrator" in text and "`ks-agent-narrate doctor`" in text and "{doctor}" not in text
    assert "<" not in text  # no HTML-looking text anywhere (Quick rejects it)
    script = code.skill_dir() / "scripts" / "uninstall.py"
    assert script.read_text() == cl.uninstall_script()  # this version's own uninstall steps
    assert "{uninstall}" not in text and f"{script} --dry-run`" in text
    assert cl.install_skill(code, "ks-agent-narrate doctor") == "current"
    script.unlink()
    assert cl.skill_state(code, "ks-agent-narrate doctor") == "outdated"
    assert cl.install_skill(code, "ks-agent-narrate doctor") == "updated" and script.exists()
    assert cl.install_skill(code, "uvx ks-agent-narrate doctor") == "updated"
    (code.skill_dir() / "SKILL.md").write_text("---\nname: ks-agent-narrator\n---\nMy own.\n")
    assert cl.install_skill(code, "ks-agent-narrate doctor") == "foreign"
    assert (code.skill_dir() / "SKILL.md").read_text().endswith("My own.\n")


# ─── Credentials ────────────────────────────────────────────────────────────


def test_credentials_file_and_lookup_order(home, monkeypatch):
    assert credentials.get("ELEVENLABS_API_KEY") == ""
    credentials.store("ELEVENLABS_API_KEY", SECRET, "file")
    path = credentials.credentials_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and credentials.file_mode_ok()
    assert credentials.get("ELEVENLABS_API_KEY") == SECRET and credentials.source("ELEVENLABS_API_KEY") == "file"
    monkeypatch.setenv("ELEVENLABS_API_KEY", "from-env")
    assert credentials.get("ELEVENLABS_API_KEY") == "from-env"
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    os.chmod(path, 0o644)
    assert credentials.file_mode_ok() is False
    assert ck.check_credentials()[0].status == "fail"
    with pytest.raises(ValueError):
        credentials.store("ELEVENLABS_API_KEY", 'has "quotes"', "file")


def test_keychain_never_sees_the_secret_in_argv(home, iso):
    where = credentials.store("ELEVENLABS_API_KEY", SECRET, "keychain")
    assert "Keychain" in where
    assert credentials.source("ELEVENLABS_API_KEY") == "keychain"
    credentials._cache.clear()
    assert credentials.get("ELEVENLABS_API_KEY") == SECRET
    argv_log = (iso / "keychain.json.argv").read_text()
    assert SECRET not in argv_log and '["-i"]' in argv_log
    # Moving it to the file removes it from the Keychain.
    credentials.store("ELEVENLABS_API_KEY", SECRET, "file")
    assert json.loads((iso / "keychain.json").read_text()) == {}


def test_aws_profiles(home):
    from ks_agent_narrator.setup.wizard import aws_profiles

    (home / ".aws").mkdir()
    (home / ".aws" / "config").write_text(
        "[default]\nregion = us-east-1\n[profile work]\nregion = us-west-2\n[sso-session corp]\nsso_region = x\n")
    (home / ".aws" / "credentials").write_text("[keys-only]\naws_access_key_id = AKIAEXAMPLE\n")
    assert aws_profiles() == {"default": "us-east-1", "work": "us-west-2", "keys-only": None}


# ─── End to end, as a user or an agent would run them ───────────────────────


def run_cli(tmp: Path, home: Path, *args: str, extra: dict | None = None, stdin: str = "") -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), **isolated_env(tmp), **(extra or {})}
    return subprocess.run(["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()),
                           sys.executable, "-m", "ks_agent_narrator", *args],
                          capture_output=True, text=True, timeout=120, input=stdin)


ALL = "claude-code,claude-desktop,kiro,codex,cursor,quick"


def test_setup_and_doctor_end_to_end(tmp_path):
    home = tmp_path / "home"
    files = seed_home(home)
    r = run_cli(tmp_path, home, "setup", "--yes", "--command", DEV_COMMAND, "--engines", "fake", "--clients", ALL)
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    assert "Claude Code: updated" in out and "Kiro: added" in out and "Codex: updated" in out
    assert '"mcpServers"' in out  # Quick's paste block
    assert "If you can hear this, you're set." in played(tmp_path)[-1]
    for key, path in files.items():
        servers = (json.loads(path.read_text())["mcpServers"] if key != "codex" else None)
        if servers is not None:
            assert servers["ks-agent-narrator"]["args"] == ["-m", "ks_agent_narrator", "mcp"]
    assert (home / ".claude" / "skills" / "ks-agent-narrator" / "SKILL.md").exists()
    assert (home / ".kiro" / "skills" / "ks-agent-narrator" / "SKILL.md").exists()
    assert (home / ".agents" / "skills" / "ks-agent-narrator" / "SKILL.md").exists()  # Codex
    assert (home / ".cursor" / "skills" / "ks-agent-narrator" / "SKILL.md").exists()
    state = json.loads((tmp_path / "config" / "setup.json").read_text())
    assert state["engines"] == ["fake"] and state["clients"] == ALL.split(",")
    assert "engine: fake" in (tmp_path / "config" / "config.yaml").read_text()

    r = run_cli(tmp_path, home, "doctor")
    assert r.returncode == 0, r.stdout
    assert "✓ Engine: fake" in r.stdout and "✓ Kiro" in r.stdout and "Everything checks out" in r.stdout

    # Break things: doctor names each one with a fix.
    kiro = json.loads(files["kiro"].read_text())
    del kiro["mcpServers"]["ks-agent-narrator"]
    files["kiro"].write_text(json.dumps(kiro))
    (home / ".claude" / "skills" / "ks-agent-narrator" / "SKILL.md").unlink()
    r = run_cli(tmp_path, home, "doctor", extra={"FAKE_ENGINE_BROKEN": "1"})
    assert r.returncode == 1
    assert "✗ Engine: fake: The fake engine is broken." in r.stdout and "→ Unset FAKE_ENGINE_BROKEN." in r.stdout
    assert "✗ Kiro: ks-agent-narrator isn't in" in r.stdout and "--clients kiro" in r.stdout
    assert "✗ Claude Code skill" in r.stdout
    data = json.loads(run_cli(tmp_path, home, "doctor", "--json").stdout)
    assert data["ok"] is False and any(c["name"] == "Kiro" and c["status"] == "fail" for c in data["checks"])

    # Setup again repairs it.
    r = run_cli(tmp_path, home, "setup", "--yes", "--command", DEV_COMMAND, "--engines", "fake", "--clients", ALL)
    assert r.returncode == 0, r.stdout
    assert "Kiro: added" in r.stdout and "Claude Code: already registered" in r.stdout
    assert run_cli(tmp_path, home, "doctor").returncode == 0


def test_setup_reports_engine_problems_and_skips_speech(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    r = run_cli(tmp_path, home, "setup", "--yes", "--command", DEV_COMMAND, "--engines", "fake",
                "--clients", "cursor", extra={"FAKE_ENGINE_BROKEN": "1"})
    assert r.returncode == 1
    assert "The fake engine is broken" in r.stdout and "Not quite done" in r.stdout
    assert played(tmp_path) == []
    assert (home / ".cursor" / "mcp.json").exists()  # registered anyway, so a fix is all that's left


def test_agent_run_never_prompts_for_a_key(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    r = run_cli(tmp_path, home, "setup", "--command", DEV_COMMAND, "--engines", "elevenlabs",
                "--clients", "none", "--no-speak", stdin="should-not-be-read\n")
    assert "Typing it needs your own hands" in r.stdout and "Never paste the key" in r.stdout
    assert r.returncode == 1 and "No ElevenLabs API key" in r.stdout
    assert not (tmp_path / "config" / "credentials").exists()


def test_setup_stores_key_from_env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    r = run_cli(tmp_path, home, "setup", "--yes", "--command", DEV_COMMAND, "--engines", "fake,elevenlabs",
                "--default-engine", "fake", "--clients", "none", "--elevenlabs-key", "env", "--store", "file",
                "--no-speak", extra={"ELEVENLABS_API_KEY": SECRET})
    assert "Stored the ElevenLabs key in" in r.stdout and SECRET not in r.stdout + r.stderr
    cred = tmp_path / "config" / "credentials"
    assert SECRET in cred.read_text() and stat.S_IMODE(cred.stat().st_mode) == 0o600


def test_check_command_json(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    r = run_cli(tmp_path, home, "check", "--engine", "fake", "--json")
    data = json.loads(r.stdout)
    assert r.returncode == 0 and data["ok"] and data["player"]
    r = run_cli(tmp_path, home, "check", "--engine", "nope", "--json")
    assert r.returncode == 1 and "Unknown engine" in json.loads(r.stdout)["problems"][0]["summary"]


# ─── The interactive prompts ────────────────────────────────────────────────


def test_prompts(monkeypatch):
    from ks_agent_narrator.setup.wizard import UI

    answers = iter(["", "9", "2,3", "x", "2", "n", ""])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    ui = UI(interactive=True)
    opts = [("a", "A"), ("b", "B"), ("c", "C")]
    assert ui.many("Pick", opts, ["a"]) == ["a"]  # Return keeps the ticked ones
    assert ui.many("Pick", opts, ["a"]) == ["b", "c"]  # a bad number asks again
    assert ui.one("One", opts, "a") == "b"
    assert ui.yes("Sure?", True) is False
    assert ui.text("Region", "us-east-1") == "us-east-1"
    quiet = UI(interactive=False)
    assert quiet.many("Pick", opts, ["c"]) == ["c"] and quiet.yes("Sure?", False) is False


def test_interactive_key_entry_is_hidden_and_stored(home, monkeypatch):
    import argparse

    from ks_agent_narrator.setup import wizard

    asked = []
    monkeypatch.setattr(wizard.getpass, "getpass", lambda prompt: asked.append(prompt) or SECRET)
    args = argparse.Namespace(elevenlabs_key=None, store=None, dry_run=False, engines_chosen=["elevenlabs"])
    assert wizard.ensure_elevenlabs_key(wizard.UI(interactive=True), args)
    assert asked and "hidden" in asked[0]
    assert credentials.source("ELEVENLABS_API_KEY") == ("keychain" if credentials.keychain_available() else "file")
    # Next time it offers to keep the key it has.
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    asked.clear()
    assert wizard.ensure_elevenlabs_key(wizard.UI(interactive=True), args) and not asked
