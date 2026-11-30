"""Locate Cursor's data directory, install, executable and version on each OS."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

WINDOWS = "windows"
MACOS = "macos"
LINUX = "linux"


def current_os() -> str:
    if sys.platform.startswith("win"):
        return WINDOWS
    if sys.platform == "darwin":
        return MACOS
    return LINUX


def is_wsl() -> bool:
    if current_os() != LINUX:
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower()
    except OSError:
        return False


def default_user_dir(os_name: str | None = None) -> Path:
    """Cursor's ``User`` directory (the parent of ``globalStorage`` and ``workspaceStorage``)."""
    os_name = os_name or current_os()
    if os_name == WINDOWS:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Cursor" / "User"
    if os_name == MACOS:
        return Path.home() / "Library" / "Application Support" / "Cursor" / "User"
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config_home) / "Cursor" / "User"


def windows_user_dirs_from_wsl() -> list[Path]:
    """Cursor ``User`` directories of Windows accounts, as seen from inside WSL."""
    found: list[Path] = []
    try:
        accounts = list(Path("/mnt/c/Users").iterdir())
    except OSError:
        return found
    for account in accounts:
        candidate = account / "AppData" / "Roaming" / "Cursor" / "User"
        try:
            if (candidate / "globalStorage" / "state.vscdb").is_file():
                found.append(candidate)
        except OSError:
            continue
    return found


def resolve_user_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    env = os.environ.get("CURSOR_ROAM_CURSOR_USER_DIR")
    if env:
        return Path(env).expanduser()
    native = default_user_dir()
    if native.exists() or not is_wsl():
        return native
    windows = windows_user_dirs_from_wsl()
    return windows[0] if len(windows) == 1 else native


def cursor_host_os(user_dir: Path) -> str:
    """OS of the Cursor app that owns ``user_dir``.

    This differs from ours only when running inside WSL against the Windows install.
    """
    if is_wsl() and str(user_dir).startswith("/mnt/"):
        return WINDOWS
    return current_os()


def is_default_user_dir(user_dir: Path) -> bool:
    host = cursor_host_os(user_dir)
    if host != current_os():
        parts = Path(user_dir).parts
        return len(parts) >= 4 and [p.lower() for p in parts[-4:]] == [
            "appdata",
            "roaming",
            "cursor",
            "user",
        ]
    return _same_path(Path(user_dir), default_user_dir(host), host)


def _same_path(a: Path, b: Path, host_os: str) -> bool:
    sa = os.path.normpath(os.path.abspath(a))
    sb = os.path.normpath(os.path.abspath(b))
    if host_os != LINUX:
        return sa.casefold() == sb.casefold()
    return sa == sb


def _windows_install_dirs(user_dir: Path | None) -> list[Path]:
    dirs: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "Programs" / "cursor")
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(env):
            dirs.append(Path(os.environ[env]) / "cursor")
    if user_dir is not None and str(user_dir).startswith("/mnt/") and len(user_dir.parents) > 2:
        # <account>/AppData/Roaming/Cursor/User -> <account>/AppData/Local/Programs/cursor
        dirs.append(user_dir.parents[2] / "Local" / "Programs" / "cursor")
    return dirs


def _mac_apps() -> list[Path]:
    return [Path("/Applications/Cursor.app"), Path.home() / "Applications" / "Cursor.app"]


def product_json_candidates(user_dir: Path | None = None) -> list[Path]:
    os_name = cursor_host_os(user_dir) if user_dir is not None else current_os()
    if os_name == WINDOWS:
        return [d / "resources" / "app" / "product.json" for d in _windows_install_dirs(user_dir)]
    if os_name == MACOS:
        return [a / "Contents" / "Resources" / "app" / "product.json" for a in _mac_apps()]
    roots = [
        Path("/opt/Cursor"),
        Path("/opt/cursor"),
        Path("/usr/share/cursor"),
        Path("/usr/lib/cursor"),
        Path.home() / ".local" / "share" / "cursor",
    ]
    exe = shutil.which("cursor")
    if exe:
        real = Path(exe).resolve()
        roots.extend(real.parents[:3])
    return [r / "resources" / "app" / "product.json" for r in roots]


def cursor_version(user_dir: Path | None = None) -> str | None:
    for candidate in product_json_candidates(user_dir):
        try:
            version = json.loads(candidate.read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError):
            continue
        if version:
            return str(version)
    return None


def cursor_launch_command() -> list[str] | None:
    """Command that starts the Cursor app. Extra args can be appended."""
    os_name = current_os()
    if os_name == WINDOWS:
        for d in _windows_install_dirs(None):
            exe = d / "Cursor.exe"
            if exe.is_file():
                return [str(exe)]
        return None
    if os_name == MACOS:
        for app in _mac_apps():
            if app.is_dir():
                return ["open", "-a", str(app), "--args"]
        return None
    exe = shutil.which("cursor")
    return [exe] if exe else None


def cursor_cli() -> str | None:
    """The ``cursor`` shell command (used for extension management)."""
    exe = shutil.which("cursor")
    if exe:
        return exe
    if current_os() == WINDOWS:
        for d in _windows_install_dirs(None):
            cmd = d / "resources" / "app" / "bin" / "cursor.cmd"
            if cmd.is_file():
                return str(cmd)
    if current_os() == MACOS:
        for app in _mac_apps():
            cli = app / "Contents" / "Resources" / "app" / "bin" / "cursor"
            if cli.is_file():
                return str(cli)
    return None
