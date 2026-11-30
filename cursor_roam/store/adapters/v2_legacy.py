"""Cursor 2.x: each workspace database lists its own chats in ``composer.composerData``."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ...identity.rewrite import dump_json
from ..sqlite_io import connect_ro, get_json
from ..writer import DbWriter
from .base import ChatIndex, Header, OpenWriter

KEY = "composer.composerData"
_ENTRY_FIELDS = ("name", "createdAt", "lastUpdatedAt", "unifiedMode", "forceMode", "isArchived")


class WorkspaceIndex(ChatIndex):
    kind = "workspace"

    def __init__(self) -> None:
        self._pending: dict[str, dict[str, dict]] = {}

    def headers(self, conn: sqlite3.Connection, workspace_dbs: dict[str, Path]) -> list[Header]:
        headers = []
        for ws_id, db_path in workspace_dbs.items():
            try:
                ws_conn = connect_ro(db_path)
            except sqlite3.Error:
                continue
            try:
                data = get_json(ws_conn, "ItemTable", KEY) or {}
            except sqlite3.Error:
                data = {}
            finally:
                ws_conn.close()
            for entry in data.get("allComposers", []):
                if isinstance(entry, dict) and entry.get("composerId"):
                    headers.append(Header.from_entry(entry, ws_id))
        return headers

    def register(self, header: Header, writer: DbWriter) -> None:
        if not header.workspace_id:
            return
        entry = {"composerId": header.composer_id}
        for field in _ENTRY_FIELDS:
            if field in header.value:
                entry[field] = header.value[field]
        entry.setdefault("name", header.name)
        if header.created_at is not None:
            entry["createdAt"] = header.created_at
        if header.last_updated_at is not None:
            entry["lastUpdatedAt"] = header.last_updated_at
        self._pending.setdefault(header.workspace_id, {})[header.composer_id] = entry

    def flush(
        self, writer: DbWriter, open_writer: OpenWriter, workspace_dbs: dict[str, Path]
    ) -> None:
        for ws_id, entries in self._pending.items():
            db_path = workspace_dbs.get(ws_id)
            if db_path is None:
                continue
            ws_writer = open_writer(db_path)
            try:
                ws_writer.begin()
                data = get_json(ws_writer.conn, "ItemTable", KEY) or {}
                existing = [
                    e
                    for e in data.get("allComposers", [])
                    if not (isinstance(e, dict) and e.get("composerId") in entries)
                ]
                data["allComposers"] = existing + list(entries.values())
                ws_writer.put("ItemTable", KEY, ("text", dump_json(data)))
                ws_writer.commit()
            finally:
                ws_writer.close()
        self._pending.clear()
