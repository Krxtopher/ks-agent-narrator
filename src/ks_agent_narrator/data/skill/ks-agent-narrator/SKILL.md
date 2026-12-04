---
name: ks-agent-narrator
description: Speak aloud on the user's computer with the ks-agent-narrator MCP server. Use when the user asks you to narrate, talk, speak out loud, read something aloud, or use the narrator.
metadata:
  managed-by: ks-agent-narrator setup
---

# ks-agent-narrator

When the user asks for narration, call the `narrator_start` tool from the ks-agent-narrator MCP server once, then follow the rules it returns for the rest of the conversation.

- Speak with `narrator_speak`. End every turn with a `narrator_speak` call that sets `final` to true.
- If the user asks for quiet, call `narrator_stop`.
- Don't run shell commands to speak; the tools do everything.

If the ks-agent-narrator tools aren't available, or `narrator_start` reports a problem, tell the user, and suggest they run `{doctor}` in a terminal. Never ask them to paste an API key into the chat.
