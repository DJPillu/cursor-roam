# How Cursor 3.2x stores chats

Research notes behind cursor-roam, from inspecting a real Cursor 3.32.10 profile on Windows 11
(424 chats, 3.1 GB database). Cursor's storage is undocumented and changes between releases;
`cursor-roam doctor` prints the layout it detects (e.g. `table/v18`).

## Where things live

Chat data is stored on the machine running the Cursor app, including chats from WSL, SSH and
dev-container windows.

| OS | Cursor `User` directory |
|---|---|
| Windows | `%APPDATA%\Cursor\User` |
| macOS | `~/Library/Application Support/Cursor/User` |
| Linux | `~/.config/Cursor/User` |

```
User/
  globalStorage/state.vscdb        chats of every workspace + the chat index
  workspaceStorage/<id>/
    workspace.json                 {"folder": "<uri>"} or {"workspace": "<.code-workspace uri>"}
    state.vscdb                    per-window UI state (open chat tabs, layout)
```

Agent transcripts are written to `~/.cursor/projects/<name>/agent-transcripts/<chatId>/<chatId>.jsonl`
on the machine that runs the agent. For WSL windows that is the **WSL** home, for everything else
the Windows/macOS home.

## Global database

SQLite in WAL mode with four tables:

| Table | Content |
|---|---|
| `ItemTable(key, value)` | app state: settings caches, Agents-window projects, header version |
| `cursorDiskKV(key, value)` | chats, messages, agent blobs, content cache |
| `composerHeaders(...)` | **the chat index** (3.2x+) |
| `remoteAgentHeaders(...)` | cloud agent index (empty locally) |

### The chat index: `composerHeaders`

```sql
CREATE TABLE composerHeaders (
  composerId TEXT PRIMARY KEY, workspaceId TEXT, createdAt INTEGER, lastUpdatedAt INTEGER,
  isArchived INTEGER, isSubagent INTEGER, recency INTEGER, checkpointAt INTEGER,
  value TEXT, subagentTypeName TEXT)
```

A chat appears in Cursor's sidebar only if it has a row here. `value` is the header JSON
(`name`, `unifiedMode`, `subtitle`, `workspaceIdentifier`, `agentLocation`, `trackedGitRepos`,
...). Some older rows have `lastUpdatedAt` NULL; the timestamp is then only in `value`.

Earlier releases used other layouts, which cursor-roam can also read and write:

| Layout | Cursor | Index |
|---|---|---|
| `table` | 3.2x+ | `composerHeaders` table; `cursorDiskKV['composer.composerHeaders.migratedToTable'] = '1'` |
| `json` | 3.0-3.1x | `ItemTable['composer.composerHeaders'] = {"allComposers": [...]}` |
| `workspace` | 2.x | each workspace DB's `ItemTable['composer.composerData'].allComposers` |

`ItemTable['composer.composerHeaders.version']` looks like `<epoch ms>-<counter>` and changes
on every index write; cursor-roam bumps it after an import. Workspace databases also contain an
(empty) `composerHeaders` table in 3.32.

`workspaceId` takes three forms:

- a `workspaceStorage` folder id (32 hex chars): chat belongs to that folder
- `empty-window`: chat started with no folder open
- a 13-digit timestamp: chat from an ephemeral (no-folder) window

### Per-chat keys in `cursorDiskKV`

| Key | Synced | Content |
|---|---|---|
| `composerData:<chat>` | yes | chat metadata, message order (`fullConversationHeadersOnly`), `conversationState`, `blobEncryptionKey`, `workspaceIdentifier`, `_v` (18 in 3.32) |
| `bubbleId:<chat>:<message>` | yes | one message each (text, tool calls, thinking, context) |
| `checkpointId:<chat>:<id>` | yes | file state before an agent turn |
| `composerConvHeaders:<chat>:<page>` | yes | rendering metadata pages |
| `messageRequestContext:<chat>:<id>` | yes | request context |
| `ofsContent:<chat>:<file uri>` | yes | original file contents (key contains a URI) |
| `codeBlockDiff:<chat>:<id>`, `codeBlockPartialInlineDiffFates:<chat>:<id>` | yes | diffs shown in the chat |
| `composer.content.<sha256>` | yes, when referenced | content cache shared by chats, referenced from messages as `composer.content.<hash>` |
| `agentKv:blob:<sha256>` | recent chats | agent state, see below |
| `composerDraft:<chat>`, `composerTranscriptHeightTail:<chat>`, `composerRootWriterDiagnostic:<chat>` | no | UI state/diagnostics |
| `inlineDiff:<workspace>:<id>` | no | keyed by workspace, not chat |

### Agent state

`composerData.conversationState` is `"~" + base64(protobuf)`. The protobuf references
`agentKv:blob:<hash>` entries by their raw 32-byte SHA-256, and blobs reference further blobs the
same way, so a chat's agent state is a Merkle tree. The key of every blob is the SHA-256 of its
value. In the profile studied, `agentKv` held 167k blobs (2.2 GB); a chat with a few hundred
messages references 500-3,000 of them. Without them a chat can be read but not continued.

### Workspace identifiers

Inside chat data, a workspace is a serialized VS Code URI:

```json
{"$mid": 1, "fsPath": "\\home\\me\\app", "_sep": 1,
 "external": "vscode-remote://wsl%2Bubuntu/home/me/app",
 "path": "/home/me/app", "scheme": "vscode-remote", "authority": "wsl+ubuntu"}
```

`fsPath` uses the separators of the OS running Cursor (`_sep: 1` marks Windows). The
`authority` may be spelled `wsl+Ubuntu` or `wsl+ubuntu`; the URI string is always lower-case.

The `workspaceStorage` folder id is computed like VS Code does:

- remote URIs (WSL, SSH, containers): `md5(uri string)`
- local folders: `md5(fsPath + salt)`, where the salt is the folder's birth time in ms (Windows,
  macOS) or inode number (Linux)

Both rules were verified against every workspace in the studied profile, so cursor-roam can
create the exact folder Cursor will look for.

### Agents window

`ItemTable['glass.localAgentProjects.v1']` lists Agents-window projects (`id`, `name`,
`workspace.uri`), and `ItemTable['glass.localAgentProjectMembership.v1']` maps chat id to
project id. cursor-roam re-creates membership when a matching project exists on the target.

## Sizes (studied profile)

| Data | Count | Size |
|---|---|---|
| `agentKv` blobs | 167,297 | 2,167 MB |
| messages (`bubbleId`) | 75,594 | 576 MB |
| `composer.content` | 6,660 | 168 MB |
| checkpoints | 1,124 | 82 MB |
| everything for 424 chats exported by cursor-roam, with agent state for 24 recent chats | 94k objects | 347 MB gzip |
