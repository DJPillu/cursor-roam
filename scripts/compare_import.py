"""Compare chats imported into a sandbox profile with the profile they came from.

For chats that landed in the same workspace, every stored value should be byte-identical,
and every agent-state blob the chat references must be present (otherwise Cursor fails
with "Blob not found" when the chat is continued).

Usage: python scripts/compare_import.py <sandbox User dir> [--reference <Cursor User dir>]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cursor_roam.chats.protobuf_refs import (  # noqa: E402
    agent_blob_closure,
    decode_conversation_state,
    hash_candidates,
)
from cursor_roam.hosts.platform import resolve_user_dir  # noqa: E402
from cursor_roam.store.sqlite_io import connect_ro  # noqa: E402

COLUMNS = (
    "composerId, workspaceId, createdAt, lastUpdatedAt, isArchived, isSubagent, "
    "recency, checkpointAt, value, subagentTypeName"
)


def json_diff(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for key in sorted(set(a) | set(b)):
            if a.get(key, "<missing>") != b.get(key, "<missing>"):
                out += json_diff(a.get(key, "<missing>"), b.get(key, "<missing>"), f"{path}.{key}")
        return out
    return [] if a == b else [(path or ".", str(a)[:80], str(b)[:80])]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sandbox", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    ref = connect_ro((args.reference or resolve_user_dir()) / "globalStorage" / "state.vscdb")
    sand = connect_ro(args.sandbox / "globalStorage" / "state.vscdb")
    rows = sand.execute(f"SELECT {COLUMNS} FROM composerHeaders").fetchall()
    stats = {"chats": len(rows), "moved": 0, "headers_same": 0, "values_same": 0, "values_diff": 0}
    closures = {"complete": 0, "incomplete": 0, "no_agent_state": 0}
    problems = []
    for row in rows:
        cid = row[0]
        original = ref.execute(
            f"SELECT {COLUMNS} FROM composerHeaders WHERE composerId = ?", (cid,)
        ).fetchone()
        moved = original is None or original[1] != row[1]
        stats["moved"] += moved
        if not moved:
            if original == row:
                stats["headers_same"] += 1
            else:
                problems.append(
                    ("header", cid, json_diff(json.loads(original[8]), json.loads(row[8])))
                )
        for key, typ, value in sand.execute(
            "SELECT key, typeof(value), CAST(value AS BLOB) FROM cursorDiskKV "
            "WHERE key LIKE ? OR key LIKE ?",
            (f"%:{cid}", f"%:{cid}:%"),
        ):
            if moved:
                continue
            theirs = ref.execute(
                "SELECT typeof(value), CAST(value AS BLOB) FROM cursorDiskKV WHERE key = ?", (key,)
            ).fetchone()
            if theirs == (typ, value):
                stats["values_same"] += 1
            else:
                stats["values_diff"] += 1
                problems.append(("value", key, "differs"))
        data = sand.execute(
            "SELECT value FROM cursorDiskKV WHERE key = ?", (f"composerData:{cid}",)
        ).fetchone()
        state = (
            decode_conversation_state(json.loads(data[0]).get("conversationState"))
            if data
            else None
        )
        roots = hash_candidates(state) if state else set()
        needed = set(agent_blob_closure(ref, roots)) if roots else set()
        if not needed:
            closures["no_agent_state"] += 1
            continue
        present = set(agent_blob_closure(sand, roots))
        closures["complete" if present == needed else "incomplete"] += 1
    print(json.dumps({"stats": stats, "agent_state": closures}, indent=1))
    for problem in problems[:20]:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
