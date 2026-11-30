# Security

## Your data

The sync data written by cursor-roam contains complete Cursor conversations: prompts, model
responses, tool calls and their output, file contents the agent read, file paths and machine
names. Treat it like your source code or your shell history:

- Use a **private** git repository or a private synced folder. Never a public repo.
- `mcp.json` secrets (tokens in `env`, `headers`, `--token` style arguments and URL query
  parameters) are replaced with placeholders before upload and kept in
  `~/.cursor-roam/secrets.json` on each machine. That file is never synced; on macOS/Linux it is
  created with mode 0600.
- Anything pasted into a chat (keys, passwords, customer data) is part of the chat and is synced
  as-is. Delete such chats in Cursor before pushing, or push only what you choose with
  `push -w <workspace>` or `push --select`.
- `scripts/make_sandbox.py --signed-in` copies your Cursor sign-in state into the sandbox
  folder. Delete sandboxes after use.

## Reporting a vulnerability

Please report security issues privately through
[GitHub security advisories](https://github.com/DJPillu/cursor-roam/security/advisories/new)
rather than in a public issue. You should get a response within a week.
