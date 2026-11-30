# Safety

cursor-roam writes into Cursor's own databases, so it is deliberately conservative.

## When it reads

`push`, `list`, `workspaces`, `doctor` and the planning step of `pull` open
`globalStorage/state.vscdb` with SQLite's read-only mode. In WAL mode, readers never block
Cursor, so this is safe while Cursor runs. Each chat is exported inside one read transaction so
it is consistent. Nothing is copied: the database can be several GB.

## When it writes

Only `pull`, `sync` (its pull part), `launch` (before starting Cursor), `watch` (while Cursor is
closed) and `undo` write, and only after these checks:

1. **No Cursor has the profile open.** Two independent signals are checked: running
   `Cursor` processes whose `--user-data-dir` matches (or that use the default profile), and the
   PID recorded in `<profile>/code.lock`, if that process is a live Cursor. In WSL, Windows
   processes are checked through `powershell.exe`/`tasklist.exe`.
2. **The storage layout is recognized** (`table`, `json` or `workspace`) and its chat format
   version is not newer than tested. Otherwise the import stops; `--allow-unknown-schema`
   overrides it.
3. **A write lock can be taken** (`BEGIN IMMEDIATE`). Each chat is imported in its own
   transaction; one failing chat does not stop the rest.

## What it writes

For each imported chat: its `cursorDiskKV` entries (rewritten for this machine's paths), any
missing `composer.content.*` and `agentKv:blob:*` entries (content-addressed, never
overwritten), one index row/entry, the `composer.composerHeaders.version` bump, and optionally
an Agents-window membership entry. If the target folder has never been opened in Cursor, a
`workspaceStorage/<id>/` folder with `workspace.json` is created, using the id Cursor itself
would compute. Transcripts are written only where no file exists yet.

It never deletes chats, never edits chats that are ahead locally, and imports a chat that was
continued on both machines as a separate copy named "... (from <machine>)".

## Undo

Before each value is replaced, its previous value (or "absent") is appended to a journal in
`~/.cursor-roam/undo/<timestamp>-pull.jsonl` and flushed to disk before the transaction commits.

```bash
cursor-roam undo --list
cursor-roam undo                 # latest import
cursor-roam undo 20261130-2126   # a specific one
```

Undo restores the database rows, removes created workspace folders and transcript files, and
renames the journal to `*.undone`. The last 20 journals are kept.

## Trying it without risk

Import into a throwaway profile first:

```bash
python scripts/make_sandbox.py ./sandbox --signed-in
cursor-roam --cursor-user-dir ./sandbox/User pull
"<Cursor executable>" --user-data-dir ./sandbox     # look at the result
python scripts/compare_import.py ./sandbox/User     # byte-level comparison with your profile
```

Delete the sandbox afterwards: with `--signed-in` it contains your Cursor sign-in.
