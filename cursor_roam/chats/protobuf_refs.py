"""Find the agent-state blobs a chat needs in order to be continued.

``composerData.conversationState`` is ``"~" + base64(protobuf)``. The protobuf references
``agentKv:blob:<sha256>`` entries by their raw 32-byte hash, and those blobs reference
further blobs the same way (a Merkle tree). We walk every length-delimited field, collect
32-byte values, and keep the ones that exist as blobs.
"""

from __future__ import annotations

import base64
import binascii
import sqlite3
from collections.abc import Callable


def _varint(data: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if i >= len(data) or shift > 63:
            raise ValueError("truncated varint")
        byte = data[i]
        i += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, i


def hash_candidates(data: bytes, max_depth: int = 8) -> set[str]:
    """Hex of every 32-byte length-delimited field, at any nesting depth."""
    found: set[str] = set()

    def walk(buf: bytes, depth: int) -> None:
        i = 0
        while i < len(buf):
            try:
                tag, i = _varint(buf, i)
            except ValueError:
                return
            wire = tag & 7
            if tag >> 3 == 0:
                return
            if wire == 0:
                try:
                    _, i = _varint(buf, i)
                except ValueError:
                    return
            elif wire == 1:
                i += 8
            elif wire == 5:
                i += 4
            elif wire == 2:
                try:
                    length, i = _varint(buf, i)
                except ValueError:
                    return
                if i + length > len(buf):
                    return
                segment = buf[i : i + length]
                i += length
                if length == 32:
                    found.add(segment.hex())
                elif depth < max_depth and length > 2:
                    walk(segment, depth + 1)
            else:
                return

    walk(data, 0)
    return found


def decode_conversation_state(state: object) -> bytes | None:
    if not isinstance(state, str) or not state:
        return None
    payload = state[1:] if state.startswith("~") else state
    try:
        return base64.b64decode(payload + "=" * (-len(payload) % 4))
    except (binascii.Error, ValueError):
        return None


def agent_blob_closure(
    conn: sqlite3.Connection,
    roots: set[str],
    on_blob: Callable[[str, bytes], None] | None = None,
    limit: int = 500_000,
) -> list[str]:
    """Hashes of all existing blobs reachable from ``roots``; ``on_blob`` sees each value."""
    seen: set[str] = set()
    order: list[str] = []
    stack = list(roots)
    while stack and len(seen) < limit:
        h = stack.pop()
        if h in seen:
            continue
        row = conn.execute(
            "SELECT CAST(value AS BLOB) FROM cursorDiskKV WHERE key = ?", ("agentKv:blob:" + h,)
        ).fetchone()
        if row is None:
            continue
        seen.add(h)
        order.append(h)
        value = row[0] or b""
        if on_blob is not None:
            on_blob(h, value)
        stack.extend(c for c in hash_candidates(value) if c not in seen)
    return order
