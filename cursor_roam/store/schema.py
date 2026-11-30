"""Fingerprint a Cursor database so we only write to layouts we understand."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from .sqlite_io import get_text, scan_prefix, table_names

INDEX_TABLE = "table"
INDEX_JSON = "json"
INDEX_WORKSPACE = "workspace"
INDEX_UNKNOWN = "unknown"

KNOWN_MAX_COMPOSER_VERSION = 18
KNOWN_INDEXES = (INDEX_TABLE, INDEX_JSON, INDEX_WORKSPACE)


@dataclass(frozen=True)
class SchemaInfo:
    index: str
    composer_version: int | None
    tables: tuple[str, ...]
    cursor_version: str | None

    @property
    def fingerprint(self) -> str:
        return (
            f"{self.index}/v{self.composer_version if self.composer_version is not None else '?'}"
        )

    @property
    def problems(self) -> list[str]:
        issues = []
        if self.index not in KNOWN_INDEXES:
            issues.append("unrecognized chat index layout")
        if self.composer_version is not None and self.composer_version > KNOWN_MAX_COMPOSER_VERSION:
            issues.append(
                f"chat format v{self.composer_version} is newer than the newest tested "
                f"(v{KNOWN_MAX_COMPOSER_VERSION})"
            )
        return issues

    @property
    def writable(self) -> bool:
        return not self.problems

    def to_json(self) -> dict:
        return {
            "index": self.index,
            "composerVersion": self.composer_version,
            "cursorVersion": self.cursor_version,
            "fingerprint": self.fingerprint,
        }


def _composer_version(conn: sqlite3.Connection) -> int | None:
    try:
        row = conn.execute(
            "SELECT MAX(CASE WHEN json_valid(value) THEN json_extract(value, '$._v') END) "
            "FROM cursorDiskKV WHERE key >= 'composerData:' AND key < 'composerData;'"
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else None
    except sqlite3.OperationalError:
        best = None
        for _, (_, data) in scan_prefix(conn, "cursorDiskKV", "composerData:"):
            try:
                v = json.loads(data).get("_v")
            except (ValueError, AttributeError):
                continue
            if isinstance(v, int) and (best is None or v > best):
                best = v
        return best


def detect(conn: sqlite3.Connection, cursor_version: str | None = None) -> SchemaInfo:
    tables = table_names(conn)
    if not {"ItemTable", "cursorDiskKV"} <= tables:
        return SchemaInfo(INDEX_UNKNOWN, None, tuple(sorted(tables)), cursor_version)
    migrated = get_text(conn, "cursorDiskKV", "composer.composerHeaders.migratedToTable") == "1"
    json_index = get_text(conn, "ItemTable", "composer.composerHeaders") is not None
    if "composerHeaders" in tables and (migrated or not json_index):
        index = INDEX_TABLE
    elif json_index:
        index = INDEX_JSON
    else:
        index = INDEX_WORKSPACE
    return SchemaInfo(index, _composer_version(conn), tuple(sorted(tables)), cursor_version)
