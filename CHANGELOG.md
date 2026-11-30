# Changelog

## 0.1.0 - 2026-11-30

First release.

- Sync Cursor chats between Windows (including WSL workspaces), macOS and Linux through a private
  git repository or a synced folder.
- Supports Cursor's `composerHeaders` table index (3.2x), the 3.0 JSON index and the 2.x
  per-workspace index.
- Project matching by git remote, with path and URI rewriting between machines; links for SSH and
  dev-container workspaces.
- Agent state (needed to continue chats) for recently active chats; transcripts; Agents-window
  project membership.
- Merge handling: new, update, skip when local is ahead, side-by-side copy when a chat was
  continued on both machines.
- Safety: read-only in-place reads, Cursor-running detection (process command lines and
  `code.lock`), schema guard, lock probe, undo journal.
- Config sync for skills, subagents, commands, rules, local plugins, hooks and `mcp.json` (with
  secret scrubbing, `${userHome}` paths and per-OS overlays), mirrored into WSL homes on Windows.
- `launch` and `watch` for hands-off syncing.
