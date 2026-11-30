"""Cursor 3.0-3.1x: chats are listed in one JSON value, ``composer.composerHeaders``."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ...identity.rewrite import dump_json
from ..sqlite_io import get_json
from ..writer import DbWriter
from .base import ChatIndex, Header, OpenWriter

KEY = "composer.composerHeaders"


def _entry(header: Header) -> dict:
    entry = dict(header.value)
    entry["composerId"] = header.composer_id
    if header.created_at is not None:
        entry["createdAt"] = header.created_at
    if header.last_updated_at is not None:
        entry["lastUpdatedAt"] = header.last_updated_at
    entry["isArchived"] = header.is_archived
    ident = dict(entry.get("workspaceIdentifier") or {})
    if header.workspace_id:
        ident["id"] = header.workspace_id
    entry["workspaceIdentifier"] = ident
    return entry


class JsonIndex(ChatIndex):
    kind = "json"

    def __init__(self) -> None:
        self._pending: dict[str, dict] = {}

    def headers(self, conn: sqlite3.Connection, workspace_dbs: dict[str, Path]) -> list[Header]:
        data = get_json(conn, "ItemTable", KEY) or {}
        headers = []
        for entry in data.get("allComposers", []):
            if isinstance(entry, dict) and entry.get("composerId"):
                ws = (entry.get("workspaceIdentifier") or {}).get("id")
                headers.append(Header.from_entry(entry, ws))
        return headers

    def register(self, header: Header, writer: DbWriter) -> None:
        self._pending[header.composer_id] = _entry(header)

    def flush(
        self, writer: DbWriter, open_writer: OpenWriter, workspace_dbs: dict[str, Path]
    ) -> None:
        if not self._pending:
            return
        data = get_json(writer.conn, "ItemTable", KEY) or {}
        entries = [
            e
            for e in data.get("allComposers", [])
            if not (isinstance(e, dict) and e.get("composerId") in self._pending)
        ]
        entries.extend(self._pending.values())
        data["allComposers"] = entries
        writer.put("ItemTable", KEY, ("text", dump_json(data)))
        self._pending.clear()
