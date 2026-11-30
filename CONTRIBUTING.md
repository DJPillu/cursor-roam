# Contributing

Thanks for helping. Cursor changes its storage often, so reports from other Cursor versions and
platforms are especially valuable. Please include the output of `cursor-roam doctor`.

## Development

```bash
git clone https://github.com/DJPillu/cursor-roam
cd cursor-roam
uv run --group dev pytest          # tests (synthetic Cursor profiles, no real data)
uv run --group dev ruff check .
uv run --group dev ruff format .
uv run cursor-roam doctor          # read-only, safe against your real profile
```

The core has no runtime dependencies; please keep it that way.

## Layout

```
cursor_roam/
  hosts/         OS specifics: Cursor paths, process detection, WSL access
  identity/      workspace URIs, project keys (git remotes), workspace ids, path rewriting
  store/         SQLite access, schema detection, index adapters, undo journal
  chats/         discovery, export (push), import (pull)
  config_sync/   user-level config files, secrets, per-OS overlays
  backends/      git and folder transports
  datastore.py   layout of the sync data
  workflows.py   push/pull/sync used by the CLI, launch and watch
```

## Testing against your own data without risk

Never point a development build at your real profile with a write command. Use a sandbox:

```bash
export CURSOR_ROAM_HOME=$PWD/sandbox/home          # separate cursor-roam state
export CURSOR_ROAM_CURSOR_HOME=$PWD/sandbox/cursor # keep transcripts out of ~/.cursor
uv run cursor-roam init --machine dev
uv run cursor-roam push --no-fetch                 # reads your real profile (read-only)
python scripts/make_sandbox.py sandbox/profile     # empty copy of your profile
uv run cursor-roam --cursor-user-dir sandbox/profile/User pull --from dev
python scripts/compare_import.py sandbox/profile/User
```

`sandbox/` is git-ignored.

## Supporting a new Cursor storage layout

1. Run `cursor-roam doctor`; an unknown layout shows as read-only.
2. Add an adapter in `cursor_roam/store/adapters/` (see `v3x_table_index.py`) and register it in
   `adapters/__init__.py` and `store/schema.py`.
3. Teach `tests/conftest.py::FakeCursor` to build that layout and add it to the parametrized
   tests.
4. If the chat format version (`composerData._v`) changed, raise `KNOWN_MAX_COMPOSER_VERSION`
   only after verifying export and import in a sandbox profile.
5. Document what you found in `docs/storage-format.md`.

## Pull requests

- Keep changes focused; add or update tests.
- `ruff check`, `ruff format --check` and `pytest` must pass (CI runs them on Linux, macOS and
  Windows).
- Note user-visible changes in `CHANGELOG.md`.
