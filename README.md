# cursor-roam

[![CI](https://github.com/DJPillu/cursor-roam/actions/workflows/ci.yml/badge.svg)](https://github.com/DJPillu/cursor-roam/actions/workflows/ci.yml)

Take your Cursor chats with you. `cursor-roam` syncs Cursor's agent/chat history (and the
user-level Cursor config that Cursor itself doesn't sync) between Windows, WSL, macOS and
Linux through a private git repository or any synced folder.

- **Works with Windows + WSL.** Chats from WSL windows live on the Windows side; cursor-roam
  reads them natively, resolves the WSL repo behind each one, and lands them in the same
  repo on your Mac (and back).
- **Matches projects, not paths.** Chats are keyed by git remote, so
  `\\wsl.localhost\Ubuntu\home\me\app` on one machine and `/Users/me/code/app` on another are the
  same project. Paths and URIs inside the chat are rewritten for the target machine.
- **Built for Cursor 3.2x.** Understands the current `composerHeaders` table, agent state
  blobs, Agents-window projects and transcripts, and refuses to write to layouts it doesn't
  recognize.
- **Safe by default.** Never writes while Cursor is running, keeps an undo journal of every
  value it replaces, and reads the database in place without copying multi-GB files.
- **Conflict-free sync data.** Each machine writes only its own manifests plus immutable,
  content-addressed objects, so concurrent pushes never produce git conflicts.

> cursor-roam is an unofficial tool. Cursor's local storage is undocumented and changes
> between releases; see [docs/storage-format.md](docs/storage-format.md) for what this
> version understands. Tested against a live Cursor 3.32 install on Windows 11 with WSL
> Ubuntu; the macOS and Linux code paths follow the same rules and are covered by CI, but
> have not been exercised against a live install yet. Reports welcome.

## What gets synced

| | Synced by cursor-roam | Notes |
|---|---|---|
| Chats / agent conversations | yes | messages, checkpoints, file snapshots, diffs, attached content |
| Agent state (needed to *continue* a chat) | chats active in the last 14 days | configurable, it is large |
| Agent transcripts (`~/.cursor/projects/*/agent-transcripts`) | yes | |
| Skills, subagents, commands, rules, local plugins, hooks | yes | `~/.cursor/...`, `~/.agents/skills` |
| `~/.cursor/mcp.json` | yes | secrets replaced with placeholders |
| `settings.json`, keybindings, snippets, extensions | optional | Cursor's Settings Sync already covers these |
| Your code | no | use git |

## Install

```bash
uv tool install git+https://github.com/DJPillu/cursor-roam
# or: pipx install git+https://github.com/DJPillu/cursor-roam
```

Python 3.11+ and git are required. There are no other dependencies. On Windows, install and run
it on **Windows** (not inside WSL): that is where Cursor keeps the chats for WSL windows too.

## Quick start

1. Create an empty **private** repository for the data, e.g. `cursor-roam-data`
   (`gh repo create cursor-roam-data --private`).
2. On every machine:

   ```bash
   cursor-roam init --remote git@github.com:<you>/cursor-roam-data.git
   cursor-roam doctor        # shows what it found
   ```

3. On the machine that has the chats: `cursor-roam push`.
4. On the other machine: quit Cursor completely, run `cursor-roam pull`, start Cursor.

From then on, either run `cursor-roam sync` now and then, or start Cursor through
`cursor-roam launch` (pulls, starts Cursor, pushes when it exits), or keep
`cursor-roam watch` running in a terminal.

```text
$ cursor-roam pull
action  from     chat                         into                                why
------  -------  ---------------------------  ----------------------------------  -------------------
new     win-pc   Fix flaky upload test        /Users/me/code/app                  not on this machine
update  win-pc   Plan the v2 API              /Users/me/code/api                  3 new message(s)
  skipped 2: no checkout of github.com/me/infra found here (open it in Cursor once, ...)
imported 2 chat(s). Start Cursor to see them.
undo with: cursor-roam undo 20261130-212605-pull.jsonl
```

## How chats find their project

Every chat belongs to a workspace (a folder, WSL folder, SSH folder, dev container, or no
folder at all). cursor-roam turns that into a **project key**:

1. an explicit link (`cursor-roam link <workspace> github.com/me/app`)
2. the folder's git remote, read directly from `.git/config` (through `\\wsl.localhost` for WSL
   folders on Windows)
3. a cached remote from an earlier run
4. otherwise the folder name

On the receiving machine the chat goes into a workspace with the same key: an existing
workspace first (preferring local/WSL over SSH), then a checkout found under your search roots
(`~`, `~/Projects`, `~/code`, ... two levels deep, including WSL homes on Windows), or a path you
set in `project_paths`. If none exists the chat is skipped with a hint. Chats without a folder go
to Cursor's no-folder window.

SSH and dev-container workspaces can't be inspected locally, so link them once:

```bash
cursor-roam workspaces                 # find the number of the SSH workspace
cursor-roam link 13 github.com/me/leaderboard
```

## Continuing chats on another machine

Reading a chat needs only its messages. Continuing it needs Cursor's agent state, which is
stored as a tree of content-addressed blobs and can be gigabytes in total. By default
cursor-roam includes agent state for chats active in the last 14 days. Change it per machine:

```bash
cursor-roam init --agent-state-days 30     # or -1 for everything, 0 for none
cursor-roam push --agent-state-days -1     # one-off
```

Older chats still sync and open normally. If you continue one on the other machine, Cursor may
report missing context.

## Config sync

`cursor-roam config push|pull|status` (also part of `sync`, `launch` and `watch`) syncs:

`~/.cursor/{skills,agents,commands,rules,plugins/local,hooks}/**`, `~/.cursor/mcp.json`,
`~/.cursor/hooks.json` and `~/.agents/skills/**`. On Windows the same files are kept in step in
your WSL home(s), so the Cursor CLI inside WSL sees them too.

- **Secrets:** values in `mcp.json` that look like credentials (`env`, `headers`, `--token x`,
  `?api_key=`) are replaced with `${secret:<server>.<field>.<name>}` before upload and restored
  from `~/.cursor-roam/secrets.json` on each machine. Missing ones are reported; set them with
  `cursor-roam config secret set <name>`.
- **Home paths** in `mcp.json` become `${userHome}`, which Cursor expands itself.
- **OS-specific entries:** `cursor-roam config os-only home/.cursor/mcp.json mcpServers.my-tool`
  keeps that server on machines running the current OS only.
- **Conflicts:** if a file changed on both sides, yours is kept and theirs is written next to
  it as `<file>.roam-conflict-<machine>`.
- `settings.json`, keybindings, snippets and the extension list are off by default (Cursor
  Settings Sync handles them). Turn on with `config_sync.include_user_settings` /
  `include_extensions` in `config.json`.

## Commands

| Command | What it does |
|---|---|
| `init [--remote URL \| --folder PATH]` | set up this machine |
| `doctor` | paths, Cursor version, storage layout, chats, machines |
| `workspaces` | workspaces with chats and their project keys |
| `list [-w WORKSPACE]` | chats |
| `push [-w WORKSPACE] [--select]` | export changed chats and upload |
| `pull [--dry-run] [--project TEXT]` | import chats from other machines (Cursor must be closed) |
| `sync` | pull (if Cursor is closed) + push, chats and config |
| `launch` | pull, start Cursor, push when it exits |
| `watch` | push on every change, pull while Cursor is closed |
| `link WORKSPACE KEY` | tie an SSH/container workspace to a project |
| `undo [JOURNAL]` | revert the latest (or a named) import |
| `config status\|push\|pull\|os-only\|secret` | user-level config sync |

## Safety

- **Reads** open `state.vscdb` read-only in place (safe while Cursor runs, no copies).
- **Writes** happen only when no Cursor process has that profile open (command-line and
  `code.lock` checks), and start with a lock probe.
- **Undo:** every replaced value is journaled under `~/.cursor-roam/undo/`; `cursor-roam undo`
  restores it.
- **Schema guard:** imports refuse unknown storage layouts and chats saved by a newer Cursor than the
  one on the receiving machine.

Details: [docs/safety.md](docs/safety.md).

## Privacy

The sync data contains your full conversations, file paths and tool output. **Use a private
repository** (or a private synced folder). Secrets in `mcp.json` are scrubbed, but anything you
pasted into a chat is in the chat. See [SECURITY.md](SECURITY.md).

## Configuration

`~/.cursor-roam/config.json` (override the folder with `CURSOR_ROAM_HOME`):

| Key | Default | Meaning |
|---|---|---|
| `machine` | hostname | name used in the sync data |
| `backend` / `remote` / `data_dir` | `git` / - / `~/.cursor-roam/data` | where the sync data lives |
| `agent_state_days` | `14` | agent state window (`-1` all, `0` none) |
| `links` | `{}` | workspace URI -> project key |
| `project_paths` | `{}` | project key -> local path or URI, for projects never opened here |
| `search_roots` | `~`, `~/Projects`, ... | where to look for checkouts |
| `wsl_distros` | all | limit which WSL distros are searched/synced |
| `resolve_ssh` | `false` | ask SSH hosts for their git remote (`ssh host git ...`) |
| `cursor_user_dir` | auto | non-default Cursor profile |
| `config_sync.*` | see above | config sync options |

## More docs

- [docs/wsl.md](docs/wsl.md): Windows + WSL specifics
- [docs/storage-format.md](docs/storage-format.md): how Cursor 3.2x stores chats (research notes)
- [docs/safety.md](docs/safety.md): what is written and how to undo it
- [CONTRIBUTING.md](CONTRIBUTING.md): development, tests, testing against a sandbox profile

## Acknowledgements

Inspired by [cursaves](https://github.com/Callum-Ward/cursaves), whose write-up of the Cursor
2.x/3.0 storage format was a useful starting point. cursor-roam is an independent implementation.

## License

[MIT](LICENSE)
