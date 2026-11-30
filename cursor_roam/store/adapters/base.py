"""The chat header model shared by every index layout."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...identity.workspace_uri import Location, parse_uri_obj

if TYPE_CHECKING:
    from ..writer import DbWriter

OpenWriter = Callable[[Path], "DbWriter"]


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


@dataclass
class Header:
    """One chat as listed in Cursor's index (what makes it show up in the sidebar)."""

    composer_id: str
    workspace_id: str | None
    value: dict = field(default_factory=dict)
    created_at: int | None = None
    last_updated_at: int | None = None
    is_archived: bool = False
    is_subagent: bool = False
    subagent_type: str | None = None
    recency: int | None = None
    checkpoint_at: int | None = None

    @property
    def name(self) -> str:
        return str(self.value.get("name") or "(untitled)")

    @property
    def updated(self) -> int:
        """Best-known last activity time (the index column can be empty for old chats)."""
        for candidate in (
            self.last_updated_at,
            self.value.get("lastUpdatedAt"),
            self.created_at,
            self.value.get("createdAt"),
        ):
            value = _int(candidate)
            if value:
                return value
        return 0

    @property
    def workspace_location(self) -> Location | None:
        ident = self.value.get("workspaceIdentifier")
        if isinstance(ident, dict):
            return parse_uri_obj(ident.get("uri"))
        return None

    def to_json(self) -> dict:
        return {
            "composerId": self.composer_id,
            "workspaceId": self.workspace_id,
            "createdAt": self.created_at,
            "lastUpdatedAt": self.last_updated_at,
            "isArchived": self.is_archived,
            "isSubagent": self.is_subagent,
            "subagentTypeName": self.subagent_type,
            "recency": self.recency,
            "checkpointAt": self.checkpoint_at,
            "value": self.value,
        }

    @classmethod
    def from_json(cls, data: dict) -> Header:
        return cls(
            composer_id=data["composerId"],
            workspace_id=data.get("workspaceId"),
            value=dict(data.get("value") or {}),
            created_at=_int(data.get("createdAt")),
            last_updated_at=_int(data.get("lastUpdatedAt")),
            is_archived=bool(data.get("isArchived")),
            is_subagent=bool(data.get("isSubagent")),
            subagent_type=data.get("subagentTypeName"),
            recency=_int(data.get("recency")),
            checkpoint_at=_int(data.get("checkpointAt")),
        )

    @classmethod
    def from_entry(cls, entry: dict, workspace_id: str | None) -> Header:
        """Build from a JSON index entry (Cursor 2.x/3.0 ``allComposers`` items)."""
        return cls(
            composer_id=entry["composerId"],
            workspace_id=workspace_id,
            value=dict(entry),
            created_at=_int(entry.get("createdAt")),
            last_updated_at=_int(entry.get("lastUpdatedAt")),
            is_archived=bool(entry.get("isArchived")),
            is_subagent=bool(entry.get("isSubagent")),
            subagent_type=entry.get("subagentTypeName"),
            recency=_int(entry.get("lastUpdatedAt")),
            checkpoint_at=_int(entry.get("conversationCheckpointLastUpdatedAt")),
        )


class ChatIndex:
    """Where a Cursor install lists its chats."""

    kind = "unknown"

    def headers(self, conn: sqlite3.Connection, workspace_dbs: dict[str, Path]) -> list[Header]:
        raise NotImplementedError

    def register(self, header: Header, writer: DbWriter) -> None:
        raise NotImplementedError

    def flush(
        self, writer: DbWriter, open_writer: OpenWriter, workspace_dbs: dict[str, Path]
    ) -> None:
        """Write anything buffered by :meth:`register` (called once per import)."""
