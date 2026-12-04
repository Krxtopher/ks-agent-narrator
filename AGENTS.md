# AGENTS.md

Notes for coding agents: how to set Agent Narrator up for a user, and how to work on its code.

## Setting up Agent Narrator

Follow these steps when a user asks you to install or set up the narrator. Setup changes the user's app settings, so show them what it will do and get their OK first. Never ask for, print or handle an API key.

**Talk the user through it.** Setup takes a few minutes and changes things on their computer, so each step below says what to tell them before you start it (**Say first**) and once it's done (**Then say**). These updates are part of what the user asked for. Give them even if you normally keep your replies short or skip narration, and send each one as a message of its own, not folded into a later one. Keep the tone calm, friendly and reassuring, in plain words rather than jargon, a sentence or two each. Put it in your own words; the examples show the tone. Leave out command output unless the user needs it to decide something.

**When something goes wrong**, say what happened and what you'll try next, without alarm, then say whether it worked. For example: "That didn't work because the narrator command isn't on your PATH yet. That's normal after a fresh install, so I'll call it by its full location instead."

1. **Check the platform.** Agent Narrator supports macOS only for now. If `uname` doesn't print `Darwin`, tell the user and stop.

   **Say first:** "I'll set up Agent Narrator for you. First, a quick check that your Mac has what it needs."

2. **Check for uv** with `uv --version`. If it's missing, ask before installing it with `brew install uv` (or `curl -LsSf https://astral.sh/uv/install.sh | sh` if there's no Homebrew).

   **Then say:** "Your Mac is ready." Mention uv only if you had to install it.

3. **Install the `ks-agent-narrate` command.** Run this outside your sandbox, after asking the user to approve it: it writes uv's cache and tool folder, which sandboxes block. The first install downloads a few hundred MB, so give it a long timeout (ten minutes) or run it in the background.

   **Say first:** "Next I'll install the narrator program itself. It's a one-time download of a few hundred MB, so it may take a minute or two."

   ```bash
   uv tool install --python 3.12 'ks-agent-narrator[all] @ git+https://github.com/Krxtopher/ks-agent-narrator'
   ```

   If `ks-agent-narrate` then isn't found, it's in `~/.local/bin`: call it by that full path, and suggest the user runs `uv tool update-shell` for their own terminal.

   **Then say:** "The narrator is installed."

4. **Find the user's apps.** This changes nothing, but it reads the user's app settings, so it may need to run outside your sandbox:

   **Say first:** "Now I'll look for the AI apps on your computer that can use the narrator. This only looks; it doesn't change anything."

   ```bash
   ks-agent-narrate setup --yes --dry-run --clients detected --engines kokoro
   ```

   The `2. Apps` line lists the apps it found, and the `4. Audio player` line says whether there's a player.

   **Then say** which apps it found, in a sentence, and whether an audio player is already there.

5. **Ask which apps and which voice engines they want**, unless they've said. Ask both at once, as two multi-select questions (where you can ask the user questions with options, such as Claude Code's question tool, set it to allow several answers). Each option is one item, so the user can tick any combination. Never offer a single-choice list of preset combinations such as "Kokoro + Polly".

   **Say first:** "I found these apps. I have two quick questions: which apps should get the narrator, and which voices you'd like."

   - **Apps:** one option per app the preview found, using its name (Claude Code, Claude Desktop, Kiro…), with a one-line note on what setup changes there. Every found app is a sensible answer.
   - **Voice engines:** exactly three options, one per engine:
     - **Kokoro** (recommended): runs on your Mac, offline, no account needed.
     - **Amazon Polly**: needs an AWS profile allowed to use Polly.
     - **ElevenLabs**: the most expressive voices; needs your own API key, which you type in your own terminal.

   If they pick more than one engine, Kokoro is the default for new conversations when it's among them; otherwise ask which should be the default. For Polly, list the profile names in `~/.aws/config` and let the user choose in a follow-up question. Don't pick one yourself, and prefer a least-privilege profile over an admin or production one. ElevenLabs needs an API key, which the user types themselves (step 8).

6. **Preview the user's choices** and show them the plan in plain words: which apps change, which engines, and anything it will download or store.

   **Say first:** "Here's what setup will do with your choices. Nothing changes until you say so."

   ```bash
   ks-agent-narrate setup --yes --dry-run --clients claude-code,kiro --engines kokoro,polly --polly-profile work
   ```

   `--yes` means no questions: flags and defaults decide everything. `--clients` is the exact list of apps the user chose, comma-separated; the keys are `claude-code`, `claude-desktop`, `claude-desktop-3p` (a separate build of Claude Desktop some companies use; setup finds it on its own), `kiro`, `codex`, `cursor` and `quick`. List engines comma-separated in `--engines` (`kokoro,polly,elevenlabs`); the first is the default for new conversations. For Polly add `--polly-profile <name>`, and `--polly-region <region>` only if the user names one (otherwise the profile's region is used). Add the ElevenLabs flag from step 8. Then ask the user to OK the plan.

7. **Run it for real** once the user agrees: the same flags without `--dry-run`, so nothing they didn't see is changed. Add `--install-mpv` only if the preview found no audio player and the user agrees to installing mpv with Homebrew. Run it outside your sandbox, with the user's approval, and with a long timeout: the first run downloads Kokoro's voice model. If the flags change after the preview, preview again and ask again.

   **Say first:** "Setting it up now. I'll back up each app's settings before I change them. The first time, this also downloads Kokoro's voice (about 350 MB), so it can take a few minutes."

   **Then say** what it did, in a sentence or two: which apps are connected (their settings were backed up first), which voices are ready, and that a key was saved in the Keychain, if one was.

8. **ElevenLabs keys** never go through you. Don't ask for the key in the chat, don't put it on a command line, and don't print it. To check whether it's already set, run `[ -n "$ELEVENLABS_API_KEY" ] && echo set || echo missing`. If it's set, add `--elevenlabs-key env`: setup stores it (it also looks in the user's login shell, which can differ from yours). If it's missing, setup reports it as a problem and prints a command. Give that command to the user to run in their own terminal, where they type the key with hidden input. Then run `ks-agent-narrate doctor` to confirm.

9. **Finish.** Setup ends by speaking "If you can hear this, you're set." Ask the user whether they heard it, and pass on setup's list of apps to restart. If you're running in one of those apps, the narrator's tools appear only after that restart (in Claude Code and Codex, a new session), so tell the user rather than trying to call them now.

10. **If something failed**, run `ks-agent-narrate doctor` (no flags) and follow the fixes it prints. Running setup again with the same approved flags is safe: apps already set up are left as they are.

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
