"""Cursor 3.2x+: chats are rows of the ``composerHeaders`` table in the global database."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from ..sqlite_io import get_text, table_columns
from ..writer import DbWriter
from .base import ChatIndex, Header, OpenWriter

VERSION_KEY = "composer.composerHeaders.version"


class TableIndex(ChatIndex):
    kind = "table"

    def __init__(self) -> None:
        self._columns: list[str] | None = None
        self._dirty = False

    def headers(self, conn: sqlite3.Connection, workspace_dbs: dict[str, Path]) -> list[Header]:
        self._columns = table_columns(conn, "composerHeaders")
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM composerHeaders").fetchall()
        finally:
            conn.row_factory = None
        headers = []
        for row in rows:
            data = dict(row)
            try:
                value = json.loads(data.get("value") or "{}")
            except ValueError:
                value = {}
            data["value"] = value if isinstance(value, dict) else {}
            headers.append(Header.from_json(data))
        return headers

    def register(self, header: Header, writer: DbWriter) -> None:
        if self._columns is None:
            self._columns = table_columns(writer.conn, "composerHeaders")
        row = {
            "composerId": header.composer_id,
            "workspaceId": header.workspace_id,
            "createdAt": header.created_at,
            "lastUpdatedAt": header.last_updated_at,
            "isArchived": int(header.is_archived),
            "isSubagent": int(header.is_subagent),
            "recency": header.recency,
            "checkpointAt": header.checkpoint_at,
            "value": json.dumps(header.value, separators=(",", ":"), ensure_ascii=False),
            "subagentTypeName": header.subagent_type if header.subagent_type is not None else "",
        }
        writer.upsert_row(
            "composerHeaders", "composerId", {k: v for k, v in row.items() if k in self._columns}
        )
        self._dirty = True

    def flush(
        self, writer: DbWriter, open_writer: OpenWriter, workspace_dbs: dict[str, Path]
    ) -> None:
        if not self._dirty:
            return
        current = get_text(writer.conn, "ItemTable", VERSION_KEY)
        counter = 0
        if current and "-" in current:
            try:
                counter = int(current.rsplit("-", 1)[1])
            except ValueError:
                counter = 0
        new = f"{int(time.time() * 1000)}-{counter + 1}"
        writer.put("ItemTable", VERSION_KEY, ("text", new.encode()))
        self._dirty = False
