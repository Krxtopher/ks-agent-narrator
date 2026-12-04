# When something's wrong

Start with doctor. It re-runs every check setup made and gives each failure a fix in plain words. In Terminal:

```bash
ks-agent-narrate doctor
```

It doesn't change your settings or any app's. Running `ks-agent-narrate setup` again fixes most of what it finds, and is safe to repeat: an app that's already set up is left as it is.

If Terminal says `ks-agent-narrate` isn't found, run `uv tool update-shell`, open a new Terminal window, and try again. If you haven't installed it yet, see the README's [By hand](../README.md#by-hand) steps.

## What doctor checks

| Check | What it means when it fails |
|---|---|
| Server command | The command your apps use to start the narrator points at something that's gone, such as a removed copy of uv |
| Settings | `~/.config/ks-agent-narrator/config.yaml` can't be read, or names an engine that doesn't exist |
| Audio player | Neither mpv nor ffplay was found, so nothing could be heard |
| Engine: kokoro, polly, elevenlabs | The engine isn't ready. Doctor starts the narrator exactly the way your apps do, so a pass here means it works in your apps too |
| Credentials file | The file holding your key can be read by other people on the computer |
| One line per app | The app's settings file is broken, the narrator isn't in it, or it points at a different copy |
| One line per app's skill | The app's *skill* is missing or out of date. A skill is a short note some apps read that tells the agent to use the narrator when you ask for narration |

## Common problems

**Nothing is heard, but there's no error.** Check the volume and the output device in System Settings > Sound, then play a test line:

```bash
ks-agent-narrate say "Testing."
```

**"No audio player was found."** Install mpv, then restart the app:

```bash
brew install mpv
```

**Kokoro says it's downloading its voice model.** That happens once, the first time. The agent tries again after a minute, or you can fetch it yourself:

```bash
ks-agent-narrate kokoro download
```

**Polly says no credentials were found, or that a credential helper wasn't found.** Sign in to AWS the way you usually do, then try again. If you have the AWS command line, `aws sts get-caller-identity --profile <your profile>` tells you whether the profile works. If you sign in through a helper program, make sure your shell profile adds its folder to PATH, then restart the app.

**ElevenLabs rejected the key.** Create a new key (see [Your ElevenLabs key](engines-and-settings.md#your-elevenlabs-key)), then run `ks-agent-narrate setup` again and answer no when it asks whether to keep the old one.

**The app doesn't show the narrator's tools.** Restart the app: in Claude Code or Codex, start a new session; quit Claude Desktop with Cmd-Q and open it again; in Kiro or Cursor, turn the server on in the MCP settings. If it still doesn't appear, run doctor to see whether the app's settings point at the narrator.

## Where the narrator keeps its files

| Where | What |
|---|---|
| `~/.config/ks-agent-narrator/config.yaml` | Your settings |
| `~/.config/ks-agent-narrator/personalities/` and `voices/` | Your own personalities and voices |
| macOS Keychain (service `ks-agent-narrator`), or `~/.config/ks-agent-narrator/credentials` | Your ElevenLabs key, if you stored one with setup |
| `~/.config/ks-agent-narrator/setup.json` | What setup chose, so doctor can check the same things |
| `~/.cache/ks-agent-narrator/` | The speech queue and Kokoro's voice model. Safe to delete; the model downloads again |
| `<settings file>.ks-agent-narrator-backup-<date-time>` | A copy of each app settings file, saved just before setup changed it |

Setup changes these app files:

| App | Settings file | Skill folder |
|---|---|---|
| Claude Code | `~/.claude.json` | `~/.claude/skills/ks-agent-narrator` |
| Claude Desktop | `~/Library/Application Support/Claude/claude_desktop_config.json` (or `Claude-3p` in place of `Claude`) | none |
| Kiro | `~/.kiro/settings/mcp.json` | `~/.kiro/skills/ks-agent-narrator` |
| Codex | `~/.codex/config.toml` | `~/.agents/skills/ks-agent-narrator` |
| Cursor | `~/.cursor/mcp.json` | `~/.cursor/skills/ks-agent-narrator` |
| Amazon Quick | none; you pasted it into Quick's MCP settings | none |

## Removing the narrator

The easiest way is to ask. In a coding agent you set the narrator up in, such as Claude Code, Kiro, Codex or Cursor, say:

> Uninstall the narrator

The narrator's skill takes it from there. It shows you what it will remove, asks before removing anything, and tells you which apps to restart. It uses the uninstall steps that came with your copy, so they always match what setup did, even if the narrator has changed since.

You can also do it in Terminal. Preview it first; this changes nothing:

```bash
ks-agent-narrate uninstall --dry-run
```

Then run it for real. It shows the same list and asks before it changes anything:

```bash
ks-agent-narrate uninstall
```

Either way, it takes the narrator out of each app's settings (saving a backup of each file first, as setup does) and deletes the skill setup wrote. A skill setup didn't write is left alone. It deletes your ElevenLabs key from the Keychain, the narrator's settings and its cache, including Kokoro's voice model. Last, it removes the `ks-agent-narrate` command itself. Restart the apps it lists afterwards. In Amazon Quick, remove the narrator from the MCP settings yourself.

If your settings folder holds personalities or voices you made, uninstall asks whether to delete them too, and keeps them unless you say yes. Run it again whenever you like: it only removes what's left.

uv keeps cached copies of the narrator that your apps ran. To free that space too, quit your AI apps (uv waits until nothing is using its cache), then run `uv cache clean ks-agent-narrator`.

Options:

- `--settings keep` keeps `~/.config/ks-agent-narrator`, in case you come back. `--settings remove` deletes it without asking.
- `--keep-key` leaves your ElevenLabs key in the Keychain.
- `--keep-command` leaves the `ks-agent-narrate` command installed.
- `--clients kiro,cursor` takes the narrator out of just those apps. The keys are the same as setup's.

### By hand

If the command and the skills are already gone, these steps do the same thing. Do the first step for each app you connected, and the rest once.

1. In each app's settings file (table above), delete the `ks-agent-narrator` entry under `mcpServers` (in Codex, the `[mcp_servers.ks-agent-narrator]` section), or restore the backup setup left next to the file. Delete the app's `ks-agent-narrator` skill folder. In Amazon Quick, remove it from the MCP settings. Then restart the app.

2. Remove your ElevenLabs key from the Keychain, if you stored one there:

   ```bash
   security delete-generic-password -s ks-agent-narrator -a ELEVENLABS_API_KEY
   ```

3. Remove the narrator's settings, your own personalities and voices, and its cache, including Kokoro's model. Keep `~/.config/ks-agent-narrator` if you might come back:

   ```bash
   rm -rf ~/.config/ks-agent-narrator ~/.cache/ks-agent-narrator
   ```

4. Remove the `ks-agent-narrate` command:

   ```bash
   uv tool uninstall ks-agent-narrator
   ```
