import base64
import hashlib
import sqlite3

from cursor_roam.chats.protobuf_refs import (
    agent_blob_closure,
    decode_conversation_state,
    hash_candidates,
)

from .conftest import _field


def test_finds_nested_32_byte_fields():
    h1, h2 = hashlib.sha256(b"a").digest(), hashlib.sha256(b"b").digest()
    message = _field(1, h1) + _field(2, _field(5, h2) + _field(6, b"short"))
    assert hash_candidates(message) == {h1.hex(), h2.hex()}


def test_garbage_does_not_crash():
    assert hash_candidates(b"\xff\xff\xff\xff") == set()
    assert hash_candidates(b"") == set()


def test_decode_conversation_state():
    raw = _field(1, b"x" * 32)
    assert decode_conversation_state("~" + base64.b64encode(raw).decode().rstrip("=")) == raw
    assert decode_conversation_state(None) is None


def test_blob_closure_follows_tree():
    leaf = b"leaf" * 10
    mid = _field(1, hashlib.sha256(leaf).digest())
    root = _field(1, hashlib.sha256(mid).digest())
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE, value BLOB)")
    for blob in (leaf, mid, root):
        conn.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            ("agentKv:blob:" + hashlib.sha256(blob).hexdigest(), blob),
        )
    seen = {}
    found = agent_blob_closure(
        conn, {hashlib.sha256(root).hexdigest(), "00" * 32}, on_blob=seen.__setitem__
    )
    assert set(found) == {hashlib.sha256(b).hexdigest() for b in (leaf, mid, root)}
    assert seen[hashlib.sha256(leaf).hexdigest()] == leaf
