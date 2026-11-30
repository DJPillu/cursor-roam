"""cursor-roam's own files: ``~/.cursor-roam/{config.json,state.json,secrets.json,undo/,data/}``."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import socket
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_SEARCH_ROOTS = [
    "~",
    "~/Projects",
    "~/projects",
    "~/Developer",
    "~/dev",
    "~/repos",
    "~/src",
    "~/code",
    "~/git",
    "~/work",
]


def roam_home() -> Path:
    env = os.environ.get("CURSOR_ROAM_HOME")
    return Path(env).expanduser() if env else Path.home() / ".cursor-roam"


def default_machine_name() -> str:
    name = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().lower()).strip("-")
    return name or "machine"


def write_json_atomic(path: Path, data: Any, *, indent: int | None = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=indent, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


@dataclass
class ConfigSyncSettings:
    enabled: bool = True
    include_user_settings: bool = False
    include_extensions: bool = False
    wsl_homes: bool = True
    extra_paths: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)


@dataclass
class Config:
    machine: str
    install_id: str = ""
    backend: str = "git"
    remote: str | None = None
    data_dir: str = ""
    cursor_user_dir: str | None = None
    agent_state_days: int = 14
    links: dict[str, str] = field(default_factory=dict)
    project_paths: dict[str, str] = field(default_factory=dict)
    search_roots: list[str] = field(default_factory=lambda: list(DEFAULT_SEARCH_ROOTS))
    wsl_distros: list[str] | None = None
    resolve_ssh: bool = False
    config_sync: ConfigSyncSettings = field(default_factory=ConfigSyncSettings)

    @classmethod
    def load(cls, home: Path) -> Config | None:
        raw = _read_json(home / "config.json")
        if raw is None:
            return None
        known = {f.name for f in dataclasses.fields(cls)}
        values = {k: v for k, v in raw.items() if k in known}
        sync_known = {f.name for f in dataclasses.fields(ConfigSyncSettings)}
        sync_raw = values.pop("config_sync", None) or {}
        cfg = cls(**values)
        cfg.config_sync = ConfigSyncSettings(
            **{k: v for k, v in sync_raw.items() if k in sync_known}
        )
        return cfg

    def save(self, home: Path) -> None:
        write_json_atomic(home / "config.json", dataclasses.asdict(self))

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).expanduser()


class State:
    """Mutable bookkeeping that never leaves this machine."""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, Any] = _read_json(path) or {}

    def section(self, name: str) -> dict[str, Any]:
        return self.data.setdefault(name, {})

    @property
    def remote_cache(self) -> dict[str, str]:
        return self.section("remote_cache")

    @property
    def imported(self) -> dict[str, dict[str, Any]]:
        return self.section("imported")

    @property
    def config_baseline(self) -> dict[str, str]:
        return self.section("config_baseline")

    def save(self) -> None:
        write_json_atomic(self.path, self.data)


class Secrets:
    """Secret values scrubbed from synced config files (``secrets.json``, never synced)."""

    def __init__(self, path: Path):
        self.path = path
        self.values: dict[str, str] = _read_json(path) or {}

    def save(self) -> None:
        write_json_atomic(self.path, self.values)
        if os.name != "nt":
            os.chmod(self.path, 0o600)
