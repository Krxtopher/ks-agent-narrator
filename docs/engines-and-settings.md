# Engines and settings

An *engine* is the service that turns the narrator's words into speech. This guide covers what each one needs, what it does with your text, and the settings you can change. The one thing to know first: Kokoro runs on your computer and costs nothing, while Polly and ElevenLabs are cloud services that receive each spoken line and may charge for it. Your conversation itself is never sent to any of them.

## The three engines

| Engine | Where the voice is made | What you need | Good to know |
|---|---|---|---|
| Kokoro | On your computer | Nothing; its voice model (about 350 MB) downloads once | Works offline. The default |
| Amazon Polly | Amazon's cloud, in the region you choose | AWS credentials allowed to use Polly | Uses Polly's generative voices. Billed to your AWS account |
| ElevenLabs | ElevenLabs' cloud | An ElevenLabs API key with Text to Speech access | The most expressive voices, and the only engine that performs audio tags. Uses your ElevenLabs credits |

If you haven't set a default engine, the narrator starts on Kokoro and offers the others at the start of each conversation. Ask your agent to switch at any time ("use ElevenLabs"), and the choice lasts for the rest of that conversation. To add an engine you didn't install at first, run `ks-agent-narrate setup` again and choose it when asked which engines you want.

## Audio tags

*Audio tags* are stage directions in square brackets, like `[laughs]`, `[whispers]` or `[pause]`. Personalities can use them freely, because the narrator rewrites them for each engine just before speaking:

- ElevenLabs gets them as they are, and performs them (with the v3 and v4 models; v2 models get them removed).
- Polly turns pauses, and a few delivery tags such as `[softly]` and `[slowly]`, into its own markup, and drops the rest.
- Kokoro turns pauses into a short pause in the speech, and drops the rest.

## Your ElevenLabs key

To get a key, open ElevenLabs' [API keys page](https://elevenlabs.io/app/settings/api-keys), create a key, and give it access to Text to Speech. Then run `ks-agent-narrate setup`, choose ElevenLabs, and paste the key when asked; nothing shows as you type. Setup keeps it in your macOS Keychain. To keep it in a file instead, run `ks-agent-narrate setup --store file`: the file is `~/.config/ks-agent-narrator/credentials`, readable only by you.

The narrator looks for the key in this order, and uses the first it finds:

1. An `ELEVENLABS_API_KEY` variable, set in your shell profile or in the `env` section of an app's MCP settings.
2. The credentials file.
3. The Keychain.

The key is never shown on screen, written to logs, or sent anywhere but ElevenLabs. Never paste it into a chat with your agent; if an agent asks for it, decline and run setup yourself.

## Your Polly profile

Polly uses your AWS credentials, the same ones the AWS command line uses. Setup lists the profiles in `~/.aws/config` and saves the one you pick. If you sign in to AWS through a browser (SSO) or a helper program, that helper has to be on your shell's PATH, the list of folders your Mac searches for programs. Desktop apps start the narrator with only a minimal PATH, so it borrows the full one from your shell.

## Settings

Settings live in `~/.config/ks-agent-narrator/config.yaml`, a text file in the YAML format. Every setting is optional, and the file is read again each time a conversation starts narrating, so changes apply without a restart. When setup updates this file, it keeps your other settings and backs the file up first, though comments aren't kept.

To create the file if needed and open it in TextEdit, run this in Terminal:

```bash
mkdir -p ~/.config/ks-agent-narrator && touch ~/.config/ks-agent-narrator/config.yaml && open -e ~/.config/ks-agent-narrator/config.yaml
```

`engine` and `personality` go at the top. Each engine's own settings go indented under its name:

```yaml
engine: polly                # the default engine; leave it out to start on Kokoro and be offered the others
personality: sassy-assistant # the default personality
kokoro:
  speed: 1.1
polly:
  profile: work
  region: us-west-2
  speed: fast
elevenlabs:
  model_id: eleven_v4_turbo
  stability: 0.5
```

| Setting | Under | Default | What it does |
|---|---|---|---|
| `voice` | any engine | `random` | `random` draws from the personality's voice pool each conversation; a voice key or name pins one |
| `speed` | `kokoro` | `1.0` | Speaking speed, from 0.5 to 2.0 |
| `profile` | `polly` | `AWS_PROFILE`, else the default credentials | Which AWS profile to use |
| `region` | `polly` | `AWS_REGION`, else `us-east-1` | A region that offers Polly's generative voices |
| `speed` | `polly` | `medium` | `x-slow`, `slow`, `medium`, `fast` or `x-fast` |
| `model_id` | `elevenlabs` | `eleven_v4_turbo` | Which ElevenLabs model. The v3 and v4 models perform audio tags; v2 models don't |
| `stability` | `elevenlabs` | `0.5` | Lower is more expressive, higher more consistent |
| `similarity_boost` | `elevenlabs` | `0.75` | How closely to match the original voice |
| `speed` | `elevenlabs` | `1.0` | 0.7 to 1.2. Has no effect on the v4 models, including the default; to change ElevenLabs' speed, switch `model_id` to `eleven_v3` |
| `style` | `elevenlabs` | `0.0` | Style exaggeration, v2 models only |
