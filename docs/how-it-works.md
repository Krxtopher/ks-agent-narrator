# How it works

This guide explains what happens between "narrate" and the voice in your speakers, and the decisions that shaped the narrator. You don't need any of it to use Agent Narrator; it's here for the curious and for anyone changing the code.

## The big picture

The narrator is one Python package with two front doors. The main one is a local *MCP server*: your AI app starts it on your computer and calls its tools, such as "start narrating" and "say this line". The other is the `ks-agent-narrate` command, for scripts, hooks and agents that don't use MCP. Both lead to the same core, which picks the voice, prepares the text and plays the audio, and to three engines that turn text into speech: Kokoro, Amazon Polly and ElevenLabs.

```text
 Claude Code · Claude Desktop · Kiro · Codex · Cursor · Amazon Quick
            │ MCP                              │ ks-agent-narrate
            └──────────────┬───────────────────┘
                    Agent Narrator core
     session · instructions · audio tags · personalities · voices
             speech queue · cold open mixer · playback
            ┌──────────────┼───────────────────┐
         Kokoro          Polly            ElevenLabs
    (on your computer)  (AWS cloud)    (ElevenLabs cloud)
```

Everything runs on your computer as you, and there's no hosted service. The narrator never sends your conversation anywhere: only the lines it speaks go to Polly or ElevenLabs, when you use them. Installing and Kokoro's first-time model download fetch files from the internet.

## Why an MCP server

The narrator began as three separate agent skills, one per engine, that ran shell scripts. They worked, but every app needed its own allow rules and sandbox exceptions, and chat apps such as Claude Desktop and Amazon Quick can't run shell commands at all. An MCP server avoids all of that: each app approves its tools once, the server runs outside the agent's sandbox, and it remembers the conversation's voice and name, so each line is one small tool call with just the text.

The cost is that an MCP server's tool descriptions are always in the model's context. The narrator keeps to six short tools, and the detailed rules arrive only when narration starts. Apps that support *skills*, short notes an agent reads when they're relevant, also get a tiny `ks-agent-narrator` skill that reminds the agent to call the server when you ask for narration.

## What happens when you say "narrate"

1. **Start.** The agent calls `narrator_start`. The narrator checks it can really speak: the engine is installed, the credentials work (with a real, free request), and an audio player is there. If anything is missing, the agent gets plain-words steps to pass on to you, instead of lines that silently go nowhere.
2. **Choose a voice.** It loads the personality and draws a random voice from that personality's pool for the engine, so each conversation sounds a little different. The voice stays for the whole conversation.
3. **Brief the model.** It returns one set of instructions: when to speak and how long lines should be, the engine's own tips, the personality, and facts like the voice's gender and accent, the local time and which other narrators are active. The instructions never mention shell commands or files, so they work the same in a chat app as in a coding agent.
4. **Speak.** Each `narrator_speak` call returns at once, and the line is played in the background. If a line fails to play, the next tool call tells the agent, so problems don't vanish.

## Taking turns

All narrators on your computer share one *speech queue*, a folder of small files in `~/.cache/ks-agent-narrator/bus`, one per line waiting to be spoken. Lines play strictly in order, so two agents never talk over each other, and when the speaker changes, the new narrator is introduced by name. The last line of each turn is marked as final and is never dropped, even if it waits a long time. "Stop" clears the queue and silences every narrator at once.

## One personality, every engine

A personality is written once, in plain prose, and works on all three engines. Optional per-engine notes add what only one engine needs, such as which audio tags suit the character on ElevenLabs.

Audio tags, stage directions like `[laughs]` or `[pause]`, are rewritten for each engine just before speaking ([details](engines-and-settings.md#audio-tags)). This is how one personality serves every engine without the voice ever reading "laughs" aloud.

The radio-style *cold open* mixes theme music with the voice on your computer, lowering the music under each spoken part. It plays through the same player and queue as ordinary lines, so stopping it works the same way.

## Setup and doctor

Desktop apps start MCP servers with a bare environment: a minimal PATH that hides tools like Homebrew's `mpv`, and none of the variables from your shell profile. The narrator borrows PATH and its own settings from your login shell to make up for this, and setup and doctor check each engine by starting the narrator exactly the way your apps do, in that same bare environment. A pass in doctor means the apps will work too.

Setup writes each app's settings file directly, backing it up first and keeping everything else in it. Apps start the narrator with `uvx`, pinned to Python 3.12, because the newest Python can be ahead of what Kokoro's speech model supports.

Uninstall reverses setup with the same backup-first writes. It's one script that setup copies into each app's skill, so the steps that remove the narrator always come from the version that put it there. Fetching them from the repo later could get steps written for a newer version, and your apps' MCP servers aren't a safe source either, because `uvx` runs the latest code. The script needs only Python's standard library, so it works even after the `ks-agent-narrate` command is gone, and `ks-agent-narrate uninstall` runs the same file. Its list of apps and folders mirrors setup's, and a test keeps the two in step.

It works out everything to remove before touching anything, so its dry run and its real run show the same list. It only removes what setup put there: a skill without setup's marker, or personalities and voices you made, stay unless you say otherwise. It removes the command last, because that's the program doing the removing. It doesn't clean uv's cache, because uv waits for every app running a `uvx` server to quit first, which would leave uninstall hanging. It tells you the command for later instead.

## Decisions worth knowing

- **Kokoro is the default engine**, because it runs locally and needs no account. When you haven't picked an engine, the narrator says which one it's using and offers the others.
- **Secrets stay out of chats.** Your ElevenLabs key is read from the environment, a private credentials file or the macOS Keychain, and the narrator tells agents never to ask you to paste it.
- **macOS first.** Nothing in the core assumes macOS, so Windows can follow; setup's Keychain and Homebrew steps are the Mac-specific parts.

## What's next

Publishing to PyPI, so installs no longer need the git address, and Windows support.
