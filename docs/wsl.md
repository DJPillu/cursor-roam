# Windows + WSL

When you open a WSL folder in Cursor on Windows, the Cursor app runs on Windows and the
server runs inside WSL. The chats are stored on the **Windows** side
(`%APPDATA%\Cursor\User`) with workspace URIs like `vscode-remote://wsl%2Bubuntu/home/me/app`.

## Run cursor-roam on Windows

Install with `uv tool install git+https://github.com/DJPillu/cursor-roam` in PowerShell, not in a WSL
shell. From Windows, cursor-roam:

- reads the chat database directly (fast NTFS access, no copying through `/mnt/c`)
- sees `Cursor.exe`, so it knows when importing is safe
- reads each WSL workspace's `.git/config` through `\\wsl.localhost\<distro>\...` to learn the
  project's git remote
- reads and writes agent transcripts in the WSL home (`~/.cursor/projects/home-me-app/...`)
- searches your WSL home(s) for checkouts when a chat comes from another machine
- keeps config files (skills, rules, `mcp.json`, ...) in step in both your Windows home and
  your WSL home(s)

Accessing `\\wsl.localhost` starts the distro if it isn't running. Limit which distros are used
with `"wsl_distros": ["Ubuntu"]` in `~/.cursor-roam/config.json`. Docker/Rancher/Podman helper
distros are ignored automatically.

## Running inside WSL anyway

If you only use cursor-roam inside WSL, point it at the Windows profile:

```bash
cursor-roam --cursor-user-dir /mnt/c/Users/<you>/AppData/Roaming/Cursor/User doctor
```

It detects that the profile belongs to a Windows Cursor and asks Windows (through
`powershell.exe`) whether Cursor is running. Reading a multi-GB database through `/mnt/c` is
much slower than doing it natively.

## What lands where

| Chat from | On a Mac it goes to | On Windows it goes to |
|---|---|---|
| WSL folder `/home/me/app` | checkout of the same repo, e.g. `/Users/me/code/app` | that WSL folder, or another checkout of the repo |
| Windows folder `C:\Users\me\app` | checkout of the same repo | same |
| Mac folder `/Users/me/app` | | an existing workspace of the repo (WSL or Windows), else a checkout found in your search roots |
| SSH folder | after `cursor-roam link`, a checkout of the linked repo | same |
| no folder | Cursor's no-folder window | same |
