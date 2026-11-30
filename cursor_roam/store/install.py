"""One Cursor data directory: its databases, schema, chat index and workspaces."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from ..errors import RoamError
from ..hosts.platform import WINDOWS, cursor_host_os, cursor_version, is_wsl
from ..identity.workspace_uri import Location, parse_uri
from .adapters import ADAPTERS, ChatIndex, Header
from .schema import SchemaInfo, detect
from .sqlite_io import connect_ro, get_json


@dataclass(frozen=True)
class Workspace:
    id: str
    dir: Path
    uri: str | None
    location: Location | None
    is_workspace_file: bool
    mtime: float

    @property
    def db_path(self) -> Path:
        return self.dir / "state.vscdb"


def is_global_workspace_id(ws_id: str | None) -> bool:
    return not ws_id or ws_id == "empty-window" or ws_id.isdigit()


def _cursor_home_for(user_dir: Path, host_os: str) -> Path:
    env = os.environ.get("CURSOR_ROAM_CURSOR_HOME")
    if env:
        return Path(env).expanduser()
    if (
        host_os == WINDOWS
        and is_wsl()
        and str(user_dir).startswith("/mnt/")
        and len(user_dir.parents) > 3
    ):
        return user_dir.parents[3] / ".cursor"
    return Path.home() / ".cursor"


class CursorInstall:
    def __init__(self, user_dir: Path):
        self.user_dir = Path(user_dir)
        self.host_os = cursor_host_os(self.user_dir)
        self.cursor_home = _cursor_home_for(self.user_dir, self.host_os)
        self._conn: sqlite3.Connection | None = None

    @property
    def global_db(self) -> Path:
        return self.user_dir / "globalStorage" / "state.vscdb"

    @property
    def workspace_storage(self) -> Path:
        return self.user_dir / "workspaceStorage"

    def exists(self) -> bool:
        return self.global_db.is_file()

    def require(self) -> None:
        if not self.exists():
            hint = ""
            if is_wsl():
                hint = (
                    "\nInside WSL, Cursor's chats live on the Windows side. Run cursor-roam on "
                    "Windows, or pass --cursor-user-dir "
                    "/mnt/c/Users/<you>/AppData/Roaming/Cursor/User."
                )
            raise RoamError(f"No Cursor data found at {self.user_dir}.{hint}")

    def connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self.require()
            self._conn = connect_ro(self.global_db)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        self.__dict__.pop("headers_list", None)

    def refresh(self) -> None:
        """Forget cached state so the next read sees changes made by Cursor or by us."""
        self.close()
        for name in ("workspaces_list", "schema"):
            self.__dict__.pop(name, None)

    @cached_property
    def cursor_version(self) -> str | None:
        return cursor_version(self.user_dir)

    @cached_property
    def schema(self) -> SchemaInfo:
        return detect(self.connect(), self.cursor_version)

    def new_index(self) -> ChatIndex:
        adapter = ADAPTERS.get(self.schema.index)
        if adapter is None:
            raise RoamError(f"Unrecognized Cursor storage layout ({self.schema.fingerprint}).")
        return adapter()

    @cached_property
    def workspaces_list(self) -> list[Workspace]:
        found = []
        try:
            dirs = list(self.workspace_storage.iterdir())
        except OSError:
            return found
        for d in dirs:
            ws_json = d / "workspace.json"
            if not d.is_dir():
                continue
            uri = None
            is_file = False
            try:
                data = json.loads(ws_json.read_text(encoding="utf-8"))
                uri = data.get("folder") or data.get("workspace")
                is_file = bool(data.get("workspace") and not data.get("folder"))
            except (OSError, ValueError):
                pass
            try:
                mtime = (d / "state.vscdb").stat().st_mtime
            except OSError:
                mtime = 0.0
            found.append(Workspace(d.name, d, uri, parse_uri(uri), is_file, mtime))
        found.sort(key=lambda w: w.mtime, reverse=True)
        return found

    def workspaces(self) -> list[Workspace]:
        return self.workspaces_list

    def workspace(self, ws_id: str | None) -> Workspace | None:
        for ws in self.workspaces_list:
            if ws.id == ws_id:
                return ws
        return None

    def workspace_dbs(self) -> dict[str, Path]:
        return {w.id: w.db_path for w in self.workspaces_list if w.db_path.is_file()}

    @cached_property
    def headers_list(self) -> list[Header]:
        return self.new_index().headers(self.connect(), self.workspace_dbs())

    def headers(self) -> list[Header]:
        return self.headers_list

    def glass_projects(self) -> list[dict]:
        data = get_json(self.connect(), "ItemTable", "glass.localAgentProjects.v1")
        return [p for p in data if isinstance(p, dict)] if isinstance(data, list) else []

    def glass_membership(self) -> dict[str, str]:
        data = get_json(self.connect(), "ItemTable", "glass.localAgentProjectMembership.v1")
        return data if isinstance(data, dict) else {}

    def transcript_roots(self, location: Location | None) -> list[Path]:
        """``~/.cursor/projects`` directories that may hold transcripts for ``location``."""
        from ..hosts.wsl import find_distro

        if os.environ.get("CURSOR_ROAM_CURSOR_HOME"):
            return [self.cursor_home / "projects"]
        roots = []
        if location is not None and location.kind == "wsl":
            distro = find_distro(location.host)
            home = distro.home() if distro else None
            if distro and home:
                roots.append(distro.path(home.rstrip("/") + "/.cursor/projects"))
        roots.append(self.cursor_home / "projects")
        return roots


def project_dir_name(location: Location | None, workspace_id: str | None, host_os: str) -> str:
    """Name of the ``~/.cursor/projects/<name>`` folder Cursor uses for a workspace."""
    if location is None:
        return workspace_id if workspace_id and workspace_id.isdigit() else "empty-window"
    return re.sub(r"[^A-Za-z0-9]+", "-", location.fs_path(host_os)).strip("-") or "root"
