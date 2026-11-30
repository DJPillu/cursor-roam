"""Create a throwaway Cursor profile for testing imports without touching your real one.

The sandbox gets the same database schema and your ``ItemTable`` settings (so a Cursor
started on it is signed in), but no chats and no workspaces. Import into it with::

    cursor-roam --cursor-user-dir <sandbox>/User pull --from <machine>

and look at the result with ``Cursor --user-data-dir <sandbox>``. Delete the folder when
done: it contains your Cursor sign-in token.

Usage: python scripts/make_sandbox.py <sandbox-dir> [--source <Cursor User dir>]
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cursor_roam.hosts.platform import resolve_user_dir  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sandbox", type=Path)
    parser.add_argument("--source", type=Path, help="Cursor 'User' dir to copy settings from")
    parser.add_argument(
        "--signed-in",
        action="store_true",
        help="also copy 'Local State' so the sandbox can decrypt your sign-in token",
    )
    args = parser.parse_args()

    source = args.source or resolve_user_dir()
    src_db = source / "globalStorage" / "state.vscdb"
    if not src_db.is_file():
        print(f"no Cursor database at {src_db}", file=sys.stderr)
        return 1
    user = args.sandbox / "User"
    if args.sandbox.exists():
        shutil.rmtree(args.sandbox)
    (user / "globalStorage").mkdir(parents=True)
    (user / "workspaceStorage").mkdir()
    for name in ("settings.json", "keybindings.json"):
        if (source / name).is_file():
            shutil.copy2(source / name, user / name)
    if args.signed_in and (source.parent / "Local State").is_file():
        shutil.copy2(source.parent / "Local State", args.sandbox / "Local State")

    dst = sqlite3.connect((user / "globalStorage" / "state.vscdb").resolve().as_uri(), uri=True)
    dst.execute(f"ATTACH DATABASE '{src_db.resolve().as_uri()}?mode=ro' AS src")
    for (sql,) in dst.execute(
        "SELECT sql FROM src.sqlite_master WHERE type='table' AND sql IS NOT NULL"
    ).fetchall():
        dst.execute(sql)
    dst.execute("INSERT INTO ItemTable SELECT * FROM src.ItemTable")
    for key in ("composer.composerHeaders.migratedToTable",):
        dst.execute("INSERT INTO cursorDiskKV SELECT * FROM src.cursorDiskKV WHERE key = ?", (key,))
    dst.commit()
    dst.execute("DETACH DATABASE src")
    dst.execute("PRAGMA journal_mode=WAL")
    dst.close()
    print(f"sandbox ready: {user}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
