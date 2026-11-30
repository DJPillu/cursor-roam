"""Turn a workspace location into a machine-independent project key.

The key is the normalized git remote (``github.com/owner/repo``), so the same repository
matches across machines even when it is checked out at different paths, opened through
WSL on one machine and natively on another, or reached over SSH.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ..hosts.platform import WINDOWS, current_os, is_wsl
from ..hosts.wsl import find_distro
from ..settings import Config, State
from .workspace_uri import (
    CONTAINER,
    LOCAL,
    SSH,
    WSL,
    Location,
    local_location,
    parse_uri,
    wsl_location,
)

_HOME_DIR = re.compile(r"^(/home/[^/]+|/Users/[^/]+|/root|[a-z]:/users/[^/]+)$", re.IGNORECASE)
_SKIP_SEARCH = frozenset(
    {"appdata", "library", "node_modules", "applications", "pictures", "music", "movies"}
)


def normalize_remote(url: str) -> str:
    """``git@github.com:Owner/Repo.git``, ``https://github.com/owner/repo`` -> ``github.com/owner/repo``."""  # noqa: E501
    u = url.strip()
    u = re.sub(r"\.git/?$", "", u).rstrip("/")
    scp = re.match(r"^(?:[\w.+-]+@)?([\w.-]+):(?!//)(.+)$", u)
    if scp and "://" not in u and len(scp.group(1)) > 1:
        host, path = scp.groups()
    else:
        parts = urlsplit(u)
        if parts.scheme in ("", "file") or not parts.hostname:
            return "path/" + u.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
        host, path = parts.hostname, parts.path
    path = path.strip("/")
    return f"{host.lower()}/{path.lower()}"


def project_slug(key: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", key.lower()).strip("-") or "project"


def parse_git_remotes(config_text: str) -> dict[str, str]:
    remotes: dict[str, str] = {}
    section: tuple[str, str | None] | None = None
    for raw in config_text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        header = re.match(r'^\[\s*([^\]\s"]+)(?:\s+"([^"]*)")?\s*\]', line)
        if header:
            section = (header.group(1).lower(), header.group(2))
            continue
        if section and section[0] == "remote" and section[1]:
            key, sep, value = line.partition("=")
            if sep and key.strip().lower() == "url" and section[1] not in remotes:
                remotes[section[1]] = value.strip().strip('"')
    return remotes


def _git_config_for(gitdir: Path) -> Path:
    common = gitdir / "commondir"
    if common.is_file():
        gitdir = Path(os.path.normpath(gitdir / common.read_text(encoding="utf-8").strip()))
    return gitdir / "config"


def find_git_config(start: Path, inner_path: str | None = None, max_up: int = 3) -> Path | None:
    """The ``.git/config`` governing ``start``; stops before a home directory's own repo."""
    current = start
    inner = (inner_path or "").replace("\\", "/").rstrip("/")
    for level in range(max_up + 1):
        if level > 0 and inner and _HOME_DIR.match(inner):
            return None
        dotgit = current / ".git"
        try:
            if dotgit.is_dir():
                return _git_config_for(dotgit)
            if dotgit.is_file():
                m = re.match(r"gitdir:\s*(.+)", dotgit.read_text(encoding="utf-8").strip())
                if m:
                    return _git_config_for(Path(os.path.normpath(current / m.group(1).strip())))
        except OSError:
            return None
        if current.parent == current:
            return None
        current = current.parent
        inner = inner.rsplit("/", 1)[0] if "/" in inner else ""
    return None


def read_remote(path: Path, inner_path: str | None = None) -> str | None:
    config = find_git_config(path, inner_path)
    if config is None:
        return None
    try:
        remotes = parse_git_remotes(config.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if not remotes:
        return None
    return remotes.get("origin") or next(iter(remotes.values()))


@dataclass(frozen=True)
class Project:
    key: str
    resolved: bool
    source: str
    basename: str

    @property
    def slug(self) -> str:
        return project_slug(self.key)


GLOBAL_PROJECT = Project("_global", True, "global", "")


class ProjectResolver:
    def __init__(self, config: Config, state: State, host_os: str):
        self.config = config
        self.state = state
        self.host_os = host_os
        self._cache: dict[str, Project] = {}

    def native_path(self, loc: Location) -> Path | None:
        """Where this process can read the files behind ``loc``, if it can at all."""
        if loc.kind == LOCAL:
            if self.host_os == current_os():
                return Path(loc.fs_path(self.host_os))
            if self.host_os == WINDOWS and is_wsl():
                m = re.match(r"^([a-z]):(/.*)?$", loc.inner_path)
                if m:
                    return Path(f"/mnt/{m.group(1)}{m.group(2) or '/'}")
            return None
        if loc.kind == WSL:
            distro = find_distro(loc.host)
            return distro.path(loc.inner_path) if distro else None
        return None

    def _ssh_remote(self, loc: Location) -> str | None:
        if not self.config.resolve_ssh or loc.kind != SSH or not loc.host:
            return None
        try:
            out = subprocess.run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=4",
                    loc.host,
                    "git",
                    "-C",
                    loc.inner_path,
                    "config",
                    "--get",
                    "remote.origin.url",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None

    def resolve(self, loc: Location | None) -> Project:
        if loc is None:
            return GLOBAL_PROJECT
        cached = self._cache.get(loc.uri)
        if cached is not None:
            return cached
        project = self._resolve(loc)
        self._cache[loc.uri] = project
        return project

    def _resolve(self, loc: Location) -> Project:
        name = loc.basename
        link = self.config.links.get(loc.uri)
        if link:
            return Project(link, True, "link", name)
        url = None
        native = self.native_path(loc)
        if native is not None:
            start = native.parent if loc.inner_path.endswith(".code-workspace") else native
            url = read_remote(start, loc.inner_path)
        if url is None and loc.kind in (SSH, CONTAINER):
            url = self._ssh_remote(loc)
        if url:
            key = normalize_remote(url)
            self.state.remote_cache[loc.uri] = key
            return Project(key, True, "git", name)
        cached = self.state.remote_cache.get(loc.uri)
        if cached:
            return Project(cached, True, "cache", name)
        return Project(f"name/{name.lower()}", False, "name", name)

    def _search_bases(self) -> list[tuple[Path, Location]]:
        bases: list[tuple[Path, Location]] = []
        if self.host_os == current_os():
            home = Path.home()
            for root in self.config.search_roots:
                native = (
                    Path(root.replace("~", str(home), 1)) if root.startswith("~") else Path(root)
                )
                bases.append((native, local_location(str(native), self.host_os)))
        if self.host_os == WINDOWS and (current_os() == WINDOWS or is_wsl()):
            for distro in wsl_distros(self.config):
                home_posix = distro.home()
                if not home_posix:
                    continue
                for root in self.config.search_roots:
                    if not root.startswith("~"):
                        continue
                    posix = home_posix.rstrip("/") + root[1:]
                    bases.append((distro.path(posix), wsl_location(distro.name, posix)))
        return bases

    def find_checkouts(
        self, wanted: set[str] | dict[str, str], budget: int = 4000
    ) -> dict[str, Location]:
        """Search the configured roots (two levels deep) for checkouts of ``wanted`` keys.

        ``wanted`` may map each key to a preferred folder name, used when several clones of
        the same repository exist.
        """
        preferred = wanted if isinstance(wanted, dict) else {k: "" for k in wanted}
        found: dict[str, Location] = {}
        exact: set[str] = set()
        for key, path in self.config.project_paths.items():
            if key in preferred:
                loc = parse_uri(path) if "://" in path else None
                found[key] = loc or local_location(path, self.host_os)
                exact.add(key)
        names = {k.split("/", 1)[1]: k for k in preferred if k.startswith("name/")}
        seen: set[str] = set()
        for native, loc in self._search_bases():
            stack = [(native, loc, 0)]
            while stack and budget > 0 and len(exact) < len(preferred):
                directory, dloc, depth = stack.pop()
                budget -= 1
                marker = str(directory).casefold()
                if marker in seen:
                    continue
                seen.add(marker)
                try:
                    if (directory / ".git").exists():
                        url = read_remote(directory, dloc.inner_path)
                        if url:
                            key = normalize_remote(url)
                            if key in preferred and key not in exact:
                                if directory.name.casefold() == preferred[key].casefold():
                                    found[key] = dloc
                                    exact.add(key)
                                elif key not in found:
                                    found[key] = dloc
                        by_name = names.get(directory.name.casefold())
                        if by_name and by_name not in exact:
                            found[by_name] = dloc
                            exact.add(by_name)
                        if depth > 0:
                            continue
                    if depth >= 2:
                        continue
                    children = sorted(p for p in directory.iterdir() if p.is_dir())
                except OSError:
                    continue
                for child in children:
                    if child.name.startswith(".") or child.name.casefold() in _SKIP_SEARCH:
                        continue
                    stack.append((child, dloc.child(child.name), depth + 1))
        return found


def wsl_distros(config: Config):
    from ..hosts.wsl import list_distros

    distros = list_distros()
    if config.wsl_distros is not None:
        wanted = {d.casefold() for d in config.wsl_distros}
        distros = tuple(d for d in distros if d.name.casefold() in wanted)
    return distros
