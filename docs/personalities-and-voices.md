# Make it your own

The narrator's character and voice are yours to change. A *personality* is a short Markdown file describing how the narrator talks, and a *voice* is one of an engine's speakers. You can add your own of both, and they sit alongside the built-in ones.

Agent Narrator comes with three personalities:

- `default`: a sharp, friendly colleague narrating the work as you pair.
- `sassy-assistant`: a snarky, quick-witted executive assistant; mock reluctance, instant competence.
- `tal-parody`: an affectionate parody of a public-radio storyteller, who opens your session with theme music.

It also has well over a hundred voices across its three engines.

Your own personalities and voices live in `~/.config/ks-agent-narrator/`, a hidden folder in your home folder. To open it in Finder, run `mkdir -p ~/.config/ks-agent-narrator && open ~/.config/ks-agent-narrator` in Terminal. Everything there is read fresh each time a conversation starts narrating, so your edits take effect in the next conversation without restarting anything.

## Choosing one for a conversation

Ask your agent: "narrate as the sassy assistant", or "switch to a British voice". The choice lasts for the rest of that conversation. To change the default for every conversation, add this line to `~/.config/ks-agent-narrator/config.yaml` (see [Settings](engines-and-settings.md#settings) for how to open it):

```yaml
personality: sassy-assistant
```

## Writing a personality

A personality is a folder in `~/.config/ks-agent-narrator/personalities/` holding at least a `personality.md`. The folder's name is the personality's name. A folder with the same name as a built-in one replaces it.

```text
~/.config/ks-agent-narrator/personalities/ship-captain/
├── personality.md        # the character (required)
├── engines/elevenlabs.md # extra guidance for one engine (optional)
├── voices.yaml           # which voices to draw from (optional)
├── cold-open.yaml        # a theme-music opening (optional)
└── theme.mp3             # the music it plays (optional)
```

`personality.md` starts with a short header between two `---` lines (called *front matter*) holding a one-line description. Then comes the character in plain prose, the way you'd brief an actor:

```markdown
---
description: "A weathered ship captain who treats every bug as a storm to ride out"
---

When you speak as the narrator, you are a ship captain who has seen it all. You call the codebase "the ship" and the tests "the crew". Keep lines short and salty. Celebrate a passing build like land on the horizon.
```

The character only shapes spoken lines. Your agent's written replies, code and commit messages stay in its normal voice.

*Audio tags* are stage directions in square brackets, like `[laughs]` or `[whispers]`. Only ElevenLabs performs them (see [how each engine treats them](engines-and-settings.md#audio-tags)), so leave them out of `personality.md` and put any tag advice in `engines/elevenlabs.md`. That file is added only when the conversation uses ElevenLabs. `engines/kokoro.md` and `engines/polly.md` work the same way, for tips on carrying the character without tags. Avoid angle brackets in any of these files, because Amazon Quick rejects text that looks like HTML; use `{curly}` placeholders instead.

To limit a personality to certain engines, add an `engines:` list to the front matter, such as `engines: [elevenlabs]`.

## Choosing its voices

Each conversation draws a random voice from the personality's *voice pool*. `voices.yaml` sets the pool per engine: `all`, or a list of *voice keys*, the short names voices go by (like `ryan` or `amy`). `default` covers any engine you don't name.

```yaml
elevenlabs: [ryan, mark]
polly: [brian, amy]
default: all
```

Without a `voices.yaml`, the pool is just the engine's default voice: Ryan on ElevenLabs, Ruth on Polly and Daniel on Kokoro. Your own voices (below) are always added to the pool, whatever `voices.yaml` says. To see each engine's voice keys, ask your agent to list the voices, or run:

```bash
ks-agent-narrate voices --engine polly
```

## Adding a theme-music cold open

A *cold open* is a radio-style opening: music plays, ducks under a spoken teaser your agent writes, swells back, and fades out under a sign-off. `tal-parody` has one. When a personality has a `cold-open.yaml`, your agent plays it at the start instead of a greeting. It works on every engine.

```yaml
music: theme.mp3        # relative to this file
music_volume: 0.8       # 0.0 to 1.0
segments:
  - type: music-only
    duration: 2.5
  - type: speech
    duck_volume: 0.25   # how quiet the music gets under the voice
    text: "{teaser}"
  - type: music-only
    duration: 3.0
  - type: speech
    duck_volume: 0.25
    text: "From the {workspace} directory, I'm {agent}. Stay with us."
  - type: fade-out
    duration: 2.5
```

`{teaser}` is the agent's one- or two-sentence preview of the session, `{workspace}` is the project folder's name, and `{agent}` is the app's name, such as "Claude Code".

## Adding your own voices

You can add any voice an engine offers, including your own cloned or designed ElevenLabs voices. The narrator measures the new voice's loudness and evens it out with the others, so it doesn't jump out.

This adds an ElevenLabs voice by its voice ID, which you'll find on the voice's page in ElevenLabs. `--key` is the short name you'll use for it:

```bash
ks-agent-narrate voices add <voice-id> --engine elevenlabs --key captain --gender male --accent british
```

The gender and accent help personalities match their wording to the voice. To take one out again:

```bash
ks-agent-narrate voices remove captain --engine elevenlabs
```

Your voices are kept in `~/.config/ks-agent-narrator/voices/<engine>.yaml`.
