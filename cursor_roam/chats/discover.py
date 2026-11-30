"""List the chats of a Cursor install together with the workspace each belongs to."""

from __future__ import annotations

from dataclasses import dataclass

from ..identity.workspace_uri import Location
from ..store.adapters import Header
from ..store.install import CursorInstall, Workspace, is_global_workspace_id


@dataclass(frozen=True)
class ChatRef:
    header: Header
    location: Location | None
    workspace: Workspace | None

    @property
    def composer_id(self) -> str:
        return self.header.composer_id

    @property
    def is_global(self) -> bool:
        return self.location is None

    @property
    def place(self) -> tuple:
        return self.location.place_key() if self.location else ("global", "", "")


def discover(install: CursorInstall) -> list[ChatRef]:
    by_id = {w.id: w for w in install.workspaces()}
    refs = []
    for header in install.headers():
        ws = by_id.get(header.workspace_id or "")
        location = header.workspace_location
        if location is None and ws is not None and not is_global_workspace_id(header.workspace_id):
            location = ws.location
        refs.append(ChatRef(header, location, ws))
    refs.sort(key=lambda r: r.header.updated, reverse=True)
    return refs


@dataclass
class WorkspaceGroup:
    """Chats grouped by the folder they belong to (several storage ids can share one)."""

    location: Location | None
    workspace_ids: set[str]
    refs: list[ChatRef]

    @property
    def label(self) -> str:
        return self.location.label() if self.location else "(no folder)"

    @property
    def kind(self) -> str:
        return self.location.kind if self.location else "global"


def group_by_workspace(refs: list[ChatRef]) -> list[WorkspaceGroup]:
    groups: dict[tuple, WorkspaceGroup] = {}
    for ref in refs:
        group = groups.get(ref.place)
        if group is None:
            group = groups[ref.place] = WorkspaceGroup(ref.location, set(), [])
        group.refs.append(ref)
        if ref.header.workspace_id:
            group.workspace_ids.add(ref.header.workspace_id)
    ordered = sorted(
        groups.values(),
        key=lambda g: max(r.header.updated for r in g.refs),
        reverse=True,
    )
    return ordered


def select_groups(groups: list[WorkspaceGroup], selector: str) -> list[WorkspaceGroup]:
    """Pick workspace groups by list number, storage id prefix, ``global`` or path substring."""
    if selector.isdigit() and 1 <= int(selector) <= len(groups):
        return [groups[int(selector) - 1]]
    if selector.lower() in ("global", "none", "no-folder"):
        return [g for g in groups if g.location is None]
    by_id = [g for g in groups if any(i.startswith(selector) for i in g.workspace_ids)]
    if by_id:
        return by_id
    needle = selector.casefold()
    return [
        g
        for g in groups
        if g.location is not None
        and (needle in g.location.inner_path.casefold() or needle in g.location.uri.casefold())
    ]
