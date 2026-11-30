"""``cursor-roam watch``: push whenever Cursor's database changes; pull while it is closed."""

from __future__ import annotations

import time
from pathlib import Path

from .console import info, warn
from .context import Context
from .errors import RoamError
from .workflows import cursor_running, sync_all


def _signature(db: Path) -> tuple:
    parts = []
    for path in (db, db.with_name(db.name + "-wal")):
        try:
            st = path.stat()
            parts.append((st.st_mtime_ns, st.st_size))
        except OSError:
            parts.append(None)
    return tuple(parts)


def watch(ctx: Context, interval: int) -> int:
    db = ctx.install.global_db
    info(f"Watching {db} every {interval}s. Ctrl+C to stop.")
    last = None
    was_running = None
    while True:
        try:
            running = cursor_running(ctx)
            signature = _signature(db)
            changed = signature != last
            if changed or running != was_running:
                sync_all(ctx, pull=not running, push=changed, quiet=True)
                last = _signature(db)
                was_running = running
        except RoamError as exc:
            warn(str(exc))
        except KeyboardInterrupt:
            return 0
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            return 0
