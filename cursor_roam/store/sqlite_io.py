"""Helpers for Cursor's ``state.vscdb`` key-value databases.

Values are handled as ``(storage_type, raw_bytes)`` pairs so they round-trip exactly:
Cursor stores JSON as TEXT and agent blobs as BLOB, and it matters which one comes back.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

Value = tuple[str, bytes]


class DatabaseBusy(Exception):
    pass


def connect_ro(path: Path) -> sqlite3.Connection:
    """Read-only connection; safe while Cursor is running (WAL readers never block it)."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)


def connect_rw(path: Path, timeout: float = 1.0) -> sqlite3.Connection:
    return sqlite3.connect(str(path), timeout=timeout, isolation_level=None)


def upper_bound(prefix: str) -> str:
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)


def table_names(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def get(conn: sqlite3.Connection, table: str, key: str) -> Value | None:
    row = conn.execute(
        f"SELECT typeof(value), CAST(value AS BLOB) FROM {table} WHERE key = ?", (key,)
    ).fetchone()
    return (row[0], row[1] or b"") if row else None


def exists(conn: sqlite3.Connection, table: str, key: str) -> bool:
    return conn.execute(f"SELECT 1 FROM {table} WHERE key = ?", (key,)).fetchone() is not None


def get_text(conn: sqlite3.Connection, table: str, key: str) -> str | None:
    value = get(conn, table, key)
    return value[1].decode("utf-8", "replace") if value else None


def get_json(conn: sqlite3.Connection, table: str, key: str) -> Any:
    text = get_text(conn, table, key)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def scan_prefix(conn: sqlite3.Connection, table: str, prefix: str) -> Iterator[tuple[str, Value]]:
    rows = conn.execute(
        f"SELECT key, typeof(value), CAST(value AS BLOB) FROM {table} WHERE key >= ? AND key < ?",
        (prefix, upper_bound(prefix)),
    )
    for key, typ, data in rows:
        yield key, (typ, data or b"")


def keys_with_prefix(conn: sqlite3.Connection, table: str, prefix: str) -> list[str]:
    rows = conn.execute(
        f"SELECT key FROM {table} WHERE key >= ? AND key < ?", (prefix, upper_bound(prefix))
    )
    return [r[0] for r in rows]


def count_prefix(conn: sqlite3.Connection, table: str, prefix: str) -> int:
    return conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE key >= ? AND key < ?", (prefix, upper_bound(prefix))
    ).fetchone()[0]


def value_sql(value: Value) -> str:
    return "CAST(? AS TEXT)" if value[0] == "text" else "?"


def value_param(value: Value) -> Any:
    typ, data = value
    if typ == "null":
        return None
    if typ == "integer":
        return int(data.decode())
    if typ == "real":
        return float(data.decode())
    return data


def init_kv_db(path: Path) -> None:
    """Create an empty database with Cursor's two key-value tables."""
    conn = sqlite3.connect(str(path))
    try:
        for table in ("ItemTable", "cursorDiskKV"):
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {table} "
                "(key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)"
            )
        conn.commit()
    finally:
        conn.close()
