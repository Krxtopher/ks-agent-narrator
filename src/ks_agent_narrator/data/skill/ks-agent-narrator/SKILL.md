---
name: ks-agent-narrator
description: Speak aloud on the user's computer with the ks-agent-narrator MCP server. Use when the user asks you to narrate, talk, speak out loud, read something aloud, or use the narrator. Also use when the user asks to uninstall, remove or get rid of the narrator (Agent Narrator).
metadata:
  managed-by: ks-agent-narrator setup
---

# ks-agent-narrator

When the user asks for narration, call the `narrator_start` tool from the ks-agent-narrator MCP server once, then follow the rules it returns for the rest of the conversation.

- Speak with `narrator_speak`. End every turn with a `narrator_speak` call that sets `final` to true.
- If the user asks for quiet, call `narrator_stop`.
- Don't run shell commands to speak; the tools do everything.

If the ks-agent-narrator tools aren't available, or `narrator_start` reports a problem, tell the user, and suggest they run `{doctor}` in a terminal. Never ask them to paste an API key into the chat.

## Uninstalling

When the user asks to uninstall or remove the narrator, use the uninstall script that came with this skill. It matches the version that set the narrator up, so don't fetch steps from anywhere else. Don't call the narrator tools while you do this.

Keep the user posted in a calm, friendly way: before each step, say in a sentence what you're about to do; after it, say that it's done. If something goes wrong, say what happened, what you'll try next, and whether it worked. These updates are part of what the user asked for, so give them even if you normally keep your replies short.

1. **Preview.** Tell the user you'll check what the narrator added to their computer, then run this. It changes nothing, but it reads their app settings and the Keychain, so run it outside your sandbox:

   `{uninstall} --dry-run`

   Show the user the list in plain words: which apps it comes out of, that their ElevenLabs key, settings and Kokoro's voice model go too, and that the narrator's command is removed last.

2. **Ask before removing anything.** Get the user's OK for the list. If it says their settings folder holds personalities or voices they made, ask whether to delete those too, and add `--settings remove` only if they say yes. If they want to keep something, add `--keep-key` (the ElevenLabs key), `--keep-command`, or `--clients` with the apps to remove it from, and preview again.

3. **Remove it.** Run the same command with the same flags, with `--yes` in place of `--dry-run`, outside your sandbox. It also deletes this skill, so it's the last thing you run from here. If a step fails, it says how to fix it; running it again only removes what's left.

4. **Finish.** Tell the user it's done, and pass on its list of apps to restart and its notes, such as removing the narrator from Amazon Quick by hand. The narrator's tools stay listed in this app until it restarts.

If you can't run commands, give the user the command from step 1 without `--dry-run` to run in their own terminal: it shows the list and asks them before changing anything.
