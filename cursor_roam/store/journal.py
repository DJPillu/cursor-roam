"""Undo journal: every value cursor-roam replaces is recorded before the write commits.

Backing up a multi-gigabyte ``state.vscdb`` on every import is slow and fills disks, so
instead we keep the previous value of each key/row we touch. ``cursor-roam undo`` replays
a journal backwards.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .sqlite_io import Value, value_param, value_sql

KEEP_JOURNALS = 20


def _enc(value: Value | None) -> dict | None:
    if value is None:
        return None
    return {"t": value[0], "b": base64.b64encode(value[1]).decode("ascii")}


def _dec(obj: dict | None) -> Value | None:
    if obj is None:
        return None
    return (obj["t"], base64.b64decode(obj["b"]))


class UndoJournal:
    def __init__(self, directory: Path, command: str, user_dir: Path):
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = directory / f"{stamp}-{command}.jsonl"
        n = 1
        while path.exists():
            n += 1
            path = directory / f"{stamp}-{command}-{n}.jsonl"
        self.path = path
        self.entries = 0
        self._fh = open(path, "a", encoding="utf-8", newline="\n")  # noqa: SIM115 (kept open until close())
        self._write(
            {
                "op": "header",
                "version": 1,
                "created": int(time.time() * 1000),
                "command": command,
                "user_dir": str(user_dir),
            }
        )
        prune_journals(directory)

    def _write(self, record: dict) -> None:
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def kv(self, db: Path, table: str, key: str, old: Value | None) -> None:
        self.entries += 1
        self._write({"op": "kv", "db": str(db), "table": table, "key": key, "old": _enc(old)})

    def row(self, db: Path, table: str, pk_col: str, pk: Any, old: dict | None) -> None:
        self.entries += 1
        self._write(
            {"op": "row", "db": str(db), "table": table, "pk_col": pk_col, "pk": pk, "old": old}
        )

    def created(self, path: Path) -> None:
        self.entries += 1
        self._write({"op": "created", "path": str(path)})

    def flush(self) -> None:
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def close(self) -> None:
        if not self._fh.closed:
            self.flush()
            self._fh.close()
        if self.entries == 0:
            self.path.unlink(missing_ok=True)


def prune_journals(directory: Path, keep: int = KEEP_JOURNALS) -> None:
    journals = sorted(directory.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in journals[keep:]:
        stale.unlink(missing_ok=True)


def list_journals(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.jsonl"), key=lambda p: p.name, reverse=True)


def read_header(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        first = fh.readline()
    try:
        return json.loads(first)
    except ValueError:
        return {}


def undo(path: Path) -> int:
    """Replay a journal backwards. Returns the number of restored entries."""
    records = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                break
    conns: dict[str, sqlite3.Connection] = {}

    def conn_for(db: str) -> sqlite3.Connection:
        if db not in conns:
            conn = sqlite3.connect(db, timeout=2, isolation_level=None)
            conn.execute("BEGIN IMMEDIATE")
            conns[db] = conn
        return conns[db]

    restored = 0
    try:
        for rec in reversed(records):
            op = rec.get("op")
            if op == "kv":
                conn = conn_for(rec["db"])
                old = _dec(rec["old"])
                if old is None:
                    conn.execute(f"DELETE FROM {rec['table']} WHERE key = ?", (rec["key"],))
                else:
                    sql = f"INSERT OR REPLACE INTO {rec['table']}(key, value) VALUES (?, {{}})"
                    conn.execute(sql.format(value_sql(old)), (rec["key"], value_param(old)))
            elif op == "row":
                conn = conn_for(rec["db"])
                if rec["old"] is None:
                    conn.execute(
                        f"DELETE FROM {rec['table']} WHERE {rec['pk_col']} = ?", (rec["pk"],)
                    )
                else:
                    cols = list(rec["old"])
                    conn.execute(
                        f"INSERT OR REPLACE INTO {rec['table']} ({', '.join(cols)}) "
                        f"VALUES ({', '.join('?' for _ in cols)})",
                        [rec["old"][c] for c in cols],
                    )
            elif op == "created":
                target = Path(rec["path"])
                if target.is_dir():
                    db_conn = conns.pop(str(target / "state.vscdb"), None)
                    if db_conn is not None:
                        db_conn.execute("COMMIT")
                        db_conn.close()
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)
            else:
                continue
            restored += 1
        for conn in conns.values():
            conn.execute("COMMIT")
    except BaseException:
        for conn in conns.values():
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        for conn in conns.values():
            conn.close()
    path.rename(path.with_name(path.stem + ".undone"))
    return restored
