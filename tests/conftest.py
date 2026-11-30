"""Synthetic Cursor profiles for tests (never real chat data)."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import uuid
from pathlib import Path

import pytest

from cursor_roam.context import Context
from cursor_roam.identity.workspace_uri import Location
from cursor_roam.settings import Config
from cursor_roam.store.install import CursorInstall

NOW = 1_800_000_000_000


def _field(number: int, payload: bytes) -> bytes:
    tag = (number << 3) | 2
    out = bytes([tag])
    length = len(payload)
    while True:
        byte = length & 0x7F
        length >>= 7
        out += bytes([byte | (0x80 if length else 0)])
        if not length:
            break
    return out + payload


def _dump(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class FakeCursor:
    def __init__(self, root: Path, index: str = "table", host_os: str = "linux"):
        self.root = root
        self.user = root / "User"
        self.index = index
        self.host_os = host_os
        (self.user / "globalStorage").mkdir(parents=True)
        (self.user / "workspaceStorage").mkdir()
        conn = self.connect()
        conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        conn.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        if index == "table":
            conn.execute(
                "CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT, "
                "createdAt INTEGER, lastUpdatedAt INTEGER, isArchived INTEGER, isSubagent INTEGER, "
                "recency INTEGER, checkpointAt INTEGER, value TEXT, subagentTypeName TEXT)"
            )
            conn.execute(
                "INSERT INTO cursorDiskKV VALUES ('composer.composerHeaders.migratedToTable', '1')"
            )
            conn.execute(
                "INSERT INTO ItemTable VALUES ('composer.composerHeaders.version', '1000-5')"
            )
        elif index == "json":
            conn.execute(
                "INSERT INTO ItemTable VALUES ('composer.composerHeaders', ?)",
                (_dump({"allComposers": []}),),
            )
        conn.commit()
        conn.close()

    @property
    def global_db(self) -> Path:
        return self.user / "globalStorage" / "state.vscdb"

    def connect(self, db: Path | None = None) -> sqlite3.Connection:
        return sqlite3.connect(db or self.global_db)

    def install(self) -> CursorInstall:
        install = CursorInstall(self.user)
        install.host_os = self.host_os
        return install

    def add_workspace(self, loc: Location, ws_id: str | None = None) -> str:
        ws_id = ws_id or hashlib.md5(loc.uri.encode()).hexdigest()
        d = self.user / "workspaceStorage" / ws_id
        d.mkdir()
        (d / "workspace.json").write_text(json.dumps({"folder": loc.uri}), encoding="utf-8")
        conn = self.connect(d / "state.vscdb")
        conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        conn.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        if self.index == "workspace":
            conn.execute(
                "INSERT INTO ItemTable VALUES ('composer.composerData', ?)",
                (_dump({"allComposers": [], "selectedComposerIds": []}),),
            )
        conn.commit()
        conn.close()
        return ws_id

    def add_chat(
        self,
        loc: Location | None,
        ws_id: str,
        name: str = "Fix the build",
        bubbles: int = 3,
        updated: int = NOW,
        cid: str | None = None,
    ) -> str:
        cid = cid or str(uuid.uuid4())
        leaf1, leaf2 = b"leaf-one" * 4, b"leaf-two" * 5
        h1, h2 = hashlib.sha256(leaf1).digest(), hashlib.sha256(leaf2).digest()
        root = _field(1, h1) + _field(2, h2)
        hr = hashlib.sha256(root).digest()
        state = "~" + base64.b64encode(_field(1, _field(3, hr))).decode()
        content = f"print('{name}')".encode()
        content_hash = hashlib.sha256(content).hexdigest()
        ident = {"id": ws_id}
        file_uri = None
        if loc is not None:
            ident["uri"] = loc.uri_obj(self.host_os)
            file_uri = loc.child("src/app.py")
        bubble_ids = [str(uuid.uuid4()) for _ in range(bubbles)]
        composer = {
            "_v": 18,
            "composerId": cid,
            "name": name,
            "createdAt": updated - 1000,
            "lastUpdatedAt": updated,
            "conversationState": state,
            "blobEncryptionKey": "a2V5",
            "fullConversationHeadersOnly": [{"bubbleId": b, "type": 1} for b in bubble_ids],
            "workspaceIdentifier": ident,
            "context": {
                "fileSelections": [{"uri": file_uri.uri_obj(self.host_os)}] if file_uri else []
            },
        }
        conn = self.connect()
        put = conn.execute
        put("INSERT INTO cursorDiskKV VALUES (?, ?)", (f"composerData:{cid}", _dump(composer)))
        for n, bid in enumerate(bubble_ids):
            text = f"message {n}"
            if file_uri is not None:
                text += f" see {file_uri.fs_path(self.host_os)}"
            bubble = {
                "_v": 3,
                "bubbleId": bid,
                "type": 1 + n % 2,
                "text": text,
                "toolFormerData": {
                    "result": f'{{"afterContentId":"composer.content.{content_hash}"}}'
                },
            }
            put("INSERT INTO cursorDiskKV VALUES (?, ?)", (f"bubbleId:{cid}:{bid}", _dump(bubble)))
        if file_uri is not None:
            checkpoint = {
                "files": [{"uri": file_uri.uri_obj(self.host_os)}],
                "nonExistentFiles": [],
            }
            put(
                "INSERT INTO cursorDiskKV VALUES (?, ?)",
                (f"checkpointId:{cid}:{uuid.uuid4()}", _dump(checkpoint)),
            )
            put(
                "INSERT INTO cursorDiskKV VALUES (?, ?)",
                (f"ofsContent:{cid}:{file_uri.uri}", "original file text"),
            )
        put(
            "INSERT OR IGNORE INTO cursorDiskKV VALUES (?, ?)",
            (f"composer.content.{content_hash}", content.decode()),
        )
        for blob in (leaf1, leaf2, root):
            put(
                "INSERT OR IGNORE INTO cursorDiskKV VALUES (?, ?)",
                (f"agentKv:blob:{hashlib.sha256(blob).hexdigest()}", blob),
            )
        header = {
            "type": "head",
            "composerId": cid,
            "name": name,
            "lastUpdatedAt": updated,
            "createdAt": updated - 1000,
            "unifiedMode": "agent",
            "workspaceIdentifier": ident,
        }
        if self.index == "table":
            put(
                "INSERT INTO composerHeaders VALUES (?,?,?,?,?,?,?,?,?,?)",
                (cid, ws_id, updated - 1000, updated, 0, 0, updated, updated, _dump(header), ""),
            )
        elif self.index == "json":
            data = json.loads(
                conn.execute(
                    "SELECT value FROM ItemTable WHERE key='composer.composerHeaders'"
                ).fetchone()[0]
            )
            data["allComposers"].append(header)
            put("INSERT INTO ItemTable VALUES ('composer.composerHeaders', ?)", (_dump(data),))
        conn.commit()
        conn.close()
        db = self.user / "workspaceStorage" / ws_id / "state.vscdb"
        if self.index == "workspace" and db.exists():
            ws = self.connect(db)
            data = json.loads(
                ws.execute(
                    "SELECT value FROM ItemTable WHERE key='composer.composerData'"
                ).fetchone()[0]
            )
            data["allComposers"].append({"composerId": cid, "name": name, "lastUpdatedAt": updated})
            ws.execute("INSERT INTO ItemTable VALUES ('composer.composerData', ?)", (_dump(data),))
            ws.commit()
            ws.close()
        return cid

    def add_bubble(self, cid: str, text: str = "one more") -> str:
        bid = str(uuid.uuid4())
        conn = self.connect()
        conn.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            (f"bubbleId:{cid}:{bid}", _dump({"bubbleId": bid, "type": 1, "text": text})),
        )
        if self.index == "table":
            conn.execute(
                "UPDATE composerHeaders SET lastUpdatedAt = lastUpdatedAt + 1000 WHERE composerId=?",
                (cid,),
            )
        conn.commit()
        conn.close()
        return bid

    def value(self, key: str):
        conn = self.connect()
        try:
            row = conn.execute("SELECT value FROM cursorDiskKV WHERE key=?", (key,)).fetchone()
        finally:
            conn.close()
        return row[0] if row else None

    def header_row(self, cid: str):
        conn = self.connect()
        try:
            return conn.execute(
                "SELECT composerId, workspaceId, value FROM composerHeaders WHERE composerId=?",
                (cid,),
            ).fetchone()
        finally:
            conn.close()


def make_context(tmp: Path, name: str, fake: FakeCursor, data_dir: Path, **config) -> Context:
    home = tmp / f"home-{name}"
    home.mkdir(parents=True, exist_ok=True)
    cfg = Config(
        machine=name,
        install_id=name,
        backend="folder",
        data_dir=str(data_dir),
        search_roots=[],
        wsl_distros=[],
        **config,
    )
    cfg.save(home)
    ctx = Context(home, cfg, True, fake.install())
    ctx.store.init()
    return ctx


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    home = tmp_path / "fake-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CURSOR_ROAM_CURSOR_HOME", str(tmp_path / "cursor-home"))
    monkeypatch.delenv("CURSOR_ROAM_HOME", raising=False)
    monkeypatch.delenv("CURSOR_ROAM_CURSOR_USER_DIR", raising=False)
    monkeypatch.setattr("cursor_roam.identity.project.wsl_distros", lambda config: ())
    monkeypatch.setattr("cursor_roam.chats.importer.processes_using", lambda user_dir: [])
