# AGENTS.md

Notes for coding agents: how to set Agent Narrator up for a user, and how to work on its code.

## Setting up Agent Narrator

Follow these steps when a user asks you to install or set up the narrator. Setup changes the user's app settings, so show them what it will do and get their OK first. Never ask for, print or handle an API key.

### Keep the user posted

Setup takes a few minutes and changes things on the user's computer, so talk them through it as you go. Updates should be frequent, friendly, calm and reassuring, written in plain words rather than jargon. The user should always know what's happening and feel that it's going well.

- **Before each step**, say in a sentence what you're about to do and why, in everyday terms. For example: "Next I'll install the narrator program itself. It's a one-time download of a few hundred MB, so it may take a minute."
- **After each step**, say that it's done and that it worked. For example: "The narrator is installed." If the step told you something useful, like which apps it found or that an audio player is already there, mention that too.
- **When something goes wrong**, say what happened and what you'll try next, without alarm. For example: "That didn't work because the narrator command isn't on your PATH yet. That's normal after a fresh install, so I'll call it by its full location instead." Then say whether the fix worked.
- **When something changes on their computer**, say what it is and why: a program installed, an app's settings updated (and backed up), a voice model downloaded, a key saved in the Keychain.

Keep each update to a sentence or two, and leave out command output unless the user needs it to decide something.

1. **Check the platform.** Agent Narrator supports macOS only for now. If `uname` doesn't print `Darwin`, tell the user and stop.

2. **Check for uv** with `uv --version`. If it's missing, ask before installing it with `brew install uv` (or `curl -LsSf https://astral.sh/uv/install.sh | sh` if there's no Homebrew).

3. **Install the `ks-agent-narrate` command.** Run this outside your sandbox, after asking the user to approve it: it writes uv's cache and tool folder, which sandboxes block. The first install downloads a few hundred MB, so give it a long timeout (ten minutes) or run it in the background.

   ```bash
   uv tool install --python 3.12 'ks-agent-narrator[all] @ git+https://github.com/Krxtopher/ks-agent-narrator'
   ```

   If `ks-agent-narrate` then isn't found, it's in `~/.local/bin`: call it by that full path, and suggest the user runs `uv tool update-shell` for their own terminal.

4. **Ask which engines they want**, unless they've said. Ask it as a multi-select question with each engine as its own option (Kokoro, Polly, ElevenLabs) so the user can tick any combination, and give each a one-line description. Don't offer a single-choice list of preset combinations. If they choose more than one, ask which should be the default for new conversations, or use Kokoro if it's among them. Kokoro (local, offline, no account) is the default and needs nothing from them. Polly needs an AWS profile allowed to use Polly: list the profile names in `~/.aws/config` and let the user choose. Don't pick one yourself, and prefer a least-privilege profile over an admin or production one. ElevenLabs needs an API key, which the user types themselves (step 7).

5. **Preview the changes** and show the user the output. This changes nothing, but it reads the user's app settings, so it may also need to run outside your sandbox:

   ```bash
   ks-agent-narrate setup --yes --dry-run --clients detected --engines kokoro
   ```

   `--yes` means no questions: flags and defaults decide everything. List engines comma-separated in `--engines` (`kokoro,polly,elevenlabs`); the first is the default for new conversations. For Polly add `--polly-profile <name>`, and `--polly-region <region>` only if the user names one (otherwise the profile's region is used). The `2. Apps` line of the output lists the apps found. The `4. Audio player` line says whether a player was found. The client keys are `claude-code`, `claude-desktop`, `claude-desktop-3p` (a separate build of Claude Desktop some companies use; setup finds it on its own), `kiro`, `codex`, `cursor` and `quick`.

6. **Run it for real** once the user agrees. Use the same flags without `--dry-run`, and replace `--clients detected` with the exact list of apps the user approved from the preview, comma-separated, so nothing they didn't see is changed. Add `--install-mpv` only if the preview found no audio player and the user agrees to installing mpv with Homebrew. Run it outside your sandbox, with the user's approval, and with a long timeout: the first run downloads Kokoro's voice model. If the flags change after the preview, preview again and ask again.

7. **ElevenLabs keys** never go through you. Don't ask for the key in the chat, don't put it on a command line, and don't print it. To check whether it's already set, run `[ -n "$ELEVENLABS_API_KEY" ] && echo set || echo missing`. If it's set, add `--elevenlabs-key env`: setup stores it (it also looks in the user's login shell, which can differ from yours). If it's missing, setup reports it as a problem and prints a command. Give that command to the user to run in their own terminal, where they type the key with hidden input. Then run `ks-agent-narrate doctor` to confirm.

8. **Finish.** Setup ends by speaking "If you can hear this, you're set." Ask the user whether they heard it, and pass on setup's list of apps to restart. If you're running in one of those apps, the narrator's tools appear only after that restart (in Claude Code and Codex, a new session), so tell the user rather than trying to call them now.

9. **If something failed**, run `ks-agent-narrate doctor` (no flags) and follow the fixes it prints. Running setup again with the same approved flags is safe: apps already set up are left as they are.

## Removing Agent Narrator

When a user asks you to uninstall or remove the narrator, use the steps from their own install, not this repo's, which may have moved on since they set it up. If your app has the ks-agent-narrator skill, follow its "Uninstalling" section: it runs the uninstall script that setup copied in next to it. Otherwise use the user's installed command, as below, and keep them posted as you would during setup.

1. **Preview the removal** and show the user the list. This changes nothing, but it reads the user's app settings and the Keychain, so it may need to run outside your sandbox:

   ```bash
   ks-agent-narrate uninstall --dry-run
   ```

   If the command says `uninstall` isn't a choice, their copy predates it: follow the by-hand steps in [docs/troubleshooting.md](docs/troubleshooting.md#by-hand) instead. By default it removes the narrator from every app that has it, its skills, the ElevenLabs key, the settings and cache folders, and the `ks-agent-narrate` command itself. If the user's settings folder holds personalities or voices they made, the preview names them and keeps the folder. Ask the user whether to delete them, and add `--settings remove` only if they say yes. `--keep-key`, `--keep-command` and `--clients <keys>` narrow it down when the user wants to keep something.

2. **Run it for real** once the user agrees: the same flags plus `--yes`, without `--dry-run`, outside your sandbox. It removes the command last, so it's the final thing you run with it. If it reports a problem, it says how to fix it, and running it again only removes what's left.

3. **Finish.** Pass on its list of apps to restart, and its notes, such as removing the narrator from Amazon Quick by hand or an `ELEVENLABS_API_KEY` still set in the user's shell profile. If you're running in one of those apps, the narrator's tools stay listed until that restart.

## Working on the code

Agent Narrator is one Python package, `ks-agent-narrator`, in `src/ks_agent_narrator/`. [docs/how-it-works.md](docs/how-it-works.md) explains the design and the decisions behind it; read it before a change of any size, and update it when a decision changes.

- `mcp_server.py` is the stdio MCP server (stdlib JSON-RPC); `cli.py` is `ks-agent-narrate`.
- `session.py`, `steering.py`, `tags.py`, `personalities.py` and `voices.py` are the core; `bus.py` is the shared speech queue; `playback.py` and `cold_open.py` play audio.
- `engines/` holds one folder per engine, behind the interface in `engines/base.py`.
- `setup/` is setup and doctor: `clients.py` knows each app's settings, `checks.py` runs doctor, `wizard.py` is the setup flow.
- `data/` ships inside the package: personalities, shared steering rules and the trigger skill. The skill's `scripts/uninstall.py` is the uninstaller: setup copies it into each app's skill, and `ks-agent-narrate uninstall` runs it. Keep it standard-library only and Python 3.9 compatible, and keep its app list in step with `clients.py` (a test checks).

Build and test with uv. git and uv must run outside the sandbox (it blocks `.git` and uv's cache), and so must the tests, which bind a Unix socket and use the audio device:

```bash
uv sync
uv run pytest
```

Ground rules:

- Never touch the user's real app settings (Claude Code, Claude Desktop, Kiro, Codex, Cursor, Quick) or the real Keychain while developing. Tests point `HOME` and every ks-agent-narrator folder at temp directories and use a fake `security` binary; keep it that way.
- Tests must pass under a bare environment (`env -i PATH=/usr/bin:/bin`), the way desktop apps start the server.
- Text the model sees (steering, personalities, tool descriptions) has no shell commands, file paths or angle brackets; use `{curly}` placeholders.
- Error messages say what went wrong and how to fix it, in plain words, and never include secrets.
- Write docs in the house style: see the README and `docs/`.
