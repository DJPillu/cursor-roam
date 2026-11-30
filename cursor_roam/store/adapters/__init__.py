"""Chat index adapters, one per Cursor storage generation."""

from __future__ import annotations

from ..schema import INDEX_JSON, INDEX_TABLE, INDEX_WORKSPACE
from .base import ChatIndex, Header
from .v2_legacy import WorkspaceIndex
from .v3x_table_index import TableIndex
from .v30_json_index import JsonIndex

ADAPTERS: dict[str, type[ChatIndex]] = {
    INDEX_TABLE: TableIndex,
    INDEX_JSON: JsonIndex,
    INDEX_WORKSPACE: WorkspaceIndex,
}

__all__ = ["ADAPTERS", "ChatIndex", "Header", "JsonIndex", "TableIndex", "WorkspaceIndex"]
