"""Journaled writes to a Cursor database (only ever used while Cursor is closed)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .journal import UndoJournal
from .sqlite_io import DatabaseBusy, Value, connect_rw, get, value_param, value_sql


class DbWriter:
    def __init__(self, path: Path, journal: UndoJournal, *, timeout: float = 1.0):
        self.path = Path(path)
        self.journal = journal
        self.conn = connect_rw(self.path, timeout)
        self._in_tx = False
        self.changes = 0

    def begin(self) -> None:
        try:
            self.conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc) or "busy" in str(exc):
                raise DatabaseBusy(f"{self.path} is locked by another process") from exc
            raise
        self._in_tx = True

    def commit(self) -> None:
        if self._in_tx:
            self.journal.flush()
            self.conn.execute("COMMIT")
            self._in_tx = False

    def rollback(self) -> None:
        if self._in_tx:
            self.conn.execute("ROLLBACK")
            self._in_tx = False

    def put(self, table: str, key: str, value: Value) -> bool:
        old = get(self.conn, table, key)
        if old == value:
            return False
        self.journal.kv(self.path, table, key, old)
        self.conn.execute(
            f"INSERT OR REPLACE INTO {table}(key, value) VALUES (?, {value_sql(value)})",
            (key, value_param(value)),
        )
        self.changes += 1
        return True

    def put_if_absent(self, table: str, key: str, value: Value) -> bool:
        if self.conn.execute(f"SELECT 1 FROM {table} WHERE key = ?", (key,)).fetchone():
            return False
        self.journal.kv(self.path, table, key, None)
        self.conn.execute(
            f"INSERT INTO {table}(key, value) VALUES (?, {value_sql(value)})",
            (key, value_param(value)),
        )
        self.changes += 1
        return True

    def upsert_row(self, table: str, pk_col: str, row: dict[str, Any]) -> None:
        cols = list(row)
        old = self.conn.execute(
            f"SELECT {', '.join(cols)} FROM {table} WHERE {pk_col} = ?", (row[pk_col],)
        ).fetchone()
        old_row = dict(zip(cols, old, strict=True)) if old else None
        if old_row == row:
            return
        self.journal.row(self.path, table, pk_col, row[pk_col], old_row)
        self.conn.execute(
            f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})",
            [row[c] for c in cols],
        )
        self.changes += 1

    def close(self) -> None:
        try:
            self.rollback()
        finally:
            self.conn.close()
