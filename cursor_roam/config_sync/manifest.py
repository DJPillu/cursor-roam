"""Which files are synced, and from which home folders."""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path

from ..hosts.platform import LINUX, current_os, is_wsl

HOME_PATTERNS = (
    ".cursor/skills/**",
    ".cursor/agents/**",
    ".cursor/commands/**",
    ".cursor/rules/**",
    ".cursor/plugins/local/**",
    ".cursor/hooks/**",
    ".cursor/mcp.json",
    ".cursor/hooks.json",
    ".agents/skills/**",
)
USER_PATTERNS = ("settings.json", "keybindings.json", "snippets/**")
ALWAYS_EXCLUDE = (
    "**/.git/**",
    "**/node_modules/**",
    "**/__pycache__/**",
    "**/.venv/**",
    "**/.DS_Store",
    "**/Thumbs.db",
    "**/*.roam-conflict-*",
)
MAX_FILE_BYTES = 2_000_000


@dataclass(frozen=True)
class Root:
    """A folder that synced paths are relative to."""

    label: str
    namespace: str
    path: Path
    os_name: str


def config_roots(ctx) -> list[Root]:
    from ..identity.project import wsl_distros

    settings = ctx.config.config_sync
    host_os = ctx.install.host_os
    roots = [Root("home", "home", Path.home(), LINUX if is_wsl() else current_os())]
    if settings.wsl_homes and host_os == current_os() and not is_wsl():
        for distro in wsl_distros(ctx.config):
            home = distro.home()
            if home:
                roots.append(Root(f"wsl:{distro.name}", "home", distro.path(home), LINUX))
    if settings.include_user_settings:
        roots.append(Root("user", "user", ctx.install.user_dir, host_os))
    return roots


def patterns_for(namespace: str, extra: list[str]) -> tuple[str, ...]:
    base = HOME_PATTERNS if namespace == "home" else USER_PATTERNS
    mine = tuple(p.split("/", 1)[1] for p in extra if p.startswith(namespace + "/"))
    return base + mine


def _excluded(rel: str, excludes: tuple[str, ...]) -> bool:
    probe = "/" + rel
    return any(fnmatch.fnmatch(probe, "*" + pattern.lstrip("*")) for pattern in excludes)


def collect(root: Root, patterns: tuple[str, ...], excludes: tuple[str, ...]) -> dict[str, Path]:
    """``{"<namespace>/<relative path>": file}`` for every synced file under ``root``."""
    found: dict[str, Path] = {}
    for pattern in patterns:
        if pattern.endswith("/**"):
            base = root.path / pattern[:-3]
            try:
                if not base.is_dir():
                    continue
                walker = os.walk(base)
            except OSError:
                continue
            for dirpath, dirnames, filenames in walker:
                dirnames[:] = [
                    d for d in dirnames if d not in (".git", "node_modules", "__pycache__", ".venv")
                ]
                for name in filenames:
                    path = Path(dirpath) / name
                    rel = path.relative_to(root.path).as_posix()
                    found.setdefault(f"{root.namespace}/{rel}", path)
        else:
            path = root.path / pattern
            try:
                if path.is_file():
                    found[f"{root.namespace}/{pattern}"] = path
            except OSError:
                continue
    result = {}
    for rel, path in found.items():
        if _excluded(rel, excludes):
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        result[rel] = path
    return result


def target_path(root: Root, relpath: str) -> Path:
    return root.path / relpath.split("/", 1)[1]
