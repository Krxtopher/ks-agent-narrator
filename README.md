# KS Agent Narrator

**Give your AI agent a voice.**

With **Agent Narrator**, your favorite coding agent or AI desktop app will talk you through its work, speaking just enough to keep you informed on its progress and to let you know when it needs your attention. Pick from a variety of built-in personalities or define your own.

Agent Narrator works with Claude Code, Claude Desktop, Kiro, Codex, Cursor and Amazon Quick, on a Mac. (Adapting to Windows should be possible with your coding agent's help!)

To set it up, copy this prompt into a coding agent that can run commands, such as Claude Code, Kiro, Codex or Cursor:

```text
Set up Agent Narrator for me: https://github.com/Krxtopher/ks-agent-narrator
```

The agent follows the setup steps in the repo's [AGENTS.md](AGENTS.md). It finds the AI apps you have installed, shows you what it plans to change, and connects them for you. When it's done, your computer says "If you can hear this, you're set." To do it yourself instead, follow the [By hand](#by-hand) steps.

## By hand

Setup is a one-time job per computer: install the narrator and connect it to the apps you use.

The narrator is an *MCP server*, a small program on your computer that AI apps can call on for extra abilities, in this case speaking. Connecting an app means adding the narrator to that app's list of MCP servers, so the app starts it when it needs a voice. Setup does that for you, and backs up each app's settings before changing them.

The voice itself comes from one of three engines. Kokoro, the default, runs entirely on your computer and needs no account. You can add Amazon Polly (with your AWS account) or ElevenLabs (the most expressive voices, with your own API key) at any time. The narrator never sends your conversation anywhere; only the words it speaks go to Polly or ElevenLabs, if you use them, and those services may charge for it.

You need a Mac with [Homebrew](https://brew.sh). Setup installs anything else it needs, such as an audio player, after asking you.

1. Install [uv](https://docs.astral.sh/uv/), the tool that downloads and runs the narrator. In Terminal:

   ```bash
   brew install uv
   ```

2. Install the `ks-agent-narrate` command:

   ```bash
   uv tool install --python 3.12 'ks-agent-narrator[all] @ git+https://github.com/Krxtopher/ks-agent-narrator'
   ```

   If Terminal later says `ks-agent-narrate` isn't found, run `uv tool update-shell` and open a new Terminal window.

3. Preview what setup would change. This changes nothing:

   ```bash
   ks-agent-narrate setup --dry-run
   ```

4. Run setup for real:

   ```bash
   ks-agent-narrate setup
   ```

   Setup finds the AI apps you have installed and connects them for you, and fetches anything else it needs along the way. It asks only a few questions, with the usual answers already filled in, so you can mostly press Return. When it's done, your computer says "If you can hear this, you're set."

5. Restart the apps setup connected, so they pick up the narrator. Setup tells you how for each one. For Claude Desktop, quit it with Cmd-Q (closing the window isn't enough) and open it again.

### Options

- **Add an engine later.** Run `ks-agent-narrate setup` again and choose it when asked which engines you want.
- **Something not working?** Run `ks-agent-narrate doctor`. It checks everything and tells you how to fix each problem.
- **Uninstall.** Tell your coding agent "Uninstall the narrator". It shows you what it will remove and asks first. Or run `ks-agent-narrate uninstall` in Terminal. See [Removing the narrator](docs/troubleshooting.md#removing-the-narrator).

## How to use

Start narration in any chat simply by asking for it. You can also ask for a different voice ("something British"), engine ("use Polly") or personality ("be the sassy assistant").

**Examples:**
> Enable narration

> Talk to me using ElevenLabs

> Narrate this session with the sassy assistant personality and a British voice

## More to explore

**[Make it your own](docs/personalities-and-voices.md).** Write your own narrator character in a short Markdown file, give it a voice pool and even a theme-music cold open, or add your own custom ElevenLabs voices. Your creations sit alongside the built-in ones and are picked up the next time a conversation starts.

**[Engines and settings](docs/engines-and-settings.md).** What each engine needs and how it treats your text, where your key is kept, and the settings you can change, like speaking speed and the default personality.

**[When something's wrong](docs/troubleshooting.md).** What doctor checks, the most common problems with their fixes, where the narrator keeps its files, and how to remove it.

**[How it works](docs/how-it-works.md).** What happens between "narrate" and the voice in your speakers, how several agents take turns, and why it's built the way it is.
