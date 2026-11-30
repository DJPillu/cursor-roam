"""Export from one synthetic Cursor install and import into another."""

import json

import pytest

from cursor_roam.chats.discover import discover
from cursor_roam.chats.export import Pusher
from cursor_roam.chats.importer import COPY, NEW, REINDEX, SKIP, UPDATE, Importer
from cursor_roam.errors import RoamError
from cursor_roam.identity.workspace_uri import local_location, wsl_location
from cursor_roam.store.journal import list_journals, undo

from .conftest import FakeCursor, make_context

KEY = "github.com/me/app"
WSL_APP = wsl_location("ubuntu", "/home/me/app")
MAC_APP = local_location("/Users/me/code/app", "macos")


def push(ctx, days=-1):
    ctx.install.close()
    ctx.install.__dict__.pop("headers_list", None)
    return Pusher(ctx).run(discover(ctx.install), days)


def pull(ctx, **kwargs):
    ctx.install.close()
    importer = Importer(ctx)
    plans = importer.plan(importer.candidates(kwargs.pop("from_machines", None)))
    report = importer.execute(plans, **kwargs)
    ctx.install.close()
    return plans, report


@pytest.fixture
def pair(tmp_path):
    data = tmp_path / "data"
    win = FakeCursor(tmp_path / "win", host_os="windows")
    mac = FakeCursor(tmp_path / "mac", host_os="macos")
    src_ws = win.add_workspace(WSL_APP)
    dst_ws = mac.add_workspace(MAC_APP, ws_id="b" * 32)
    win_ctx = make_context(tmp_path, "win", win, data, links={WSL_APP.uri: KEY})
    mac_ctx = make_context(tmp_path, "mac", mac, data, links={MAC_APP.uri: KEY})
    return win, mac, win_ctx, mac_ctx, src_ws, dst_ws


def test_wsl_chat_lands_in_mac_checkout_with_paths_rewritten(pair):
    win, mac, win_ctx, mac_ctx, src_ws, dst_ws = pair
    cid = win.add_chat(WSL_APP, src_ws)
    report = push(win_ctx)
    assert report.exported == [cid]
    plans, result = pull(mac_ctx)
    assert [p.action for p in plans] == [NEW]
    assert len(result.applied) == 1 and not result.errors

    row = mac.header_row(cid)
    assert row[1] == dst_ws
    header = json.loads(row[2])
    assert header["workspaceIdentifier"]["id"] == dst_ws
    assert header["workspaceIdentifier"]["uri"]["external"] == MAC_APP.uri

    composer = json.loads(mac.value(f"composerData:{cid}"))
    sel = composer["context"]["fileSelections"][0]["uri"]
    assert sel["scheme"] == "file" and sel["fsPath"] == "/Users/me/code/app/src/app.py"
    assert "authority" not in sel and "_sep" not in sel
    assert composer["conversationState"].startswith("~")

    bubbles = [k for k in _keys(mac) if k.startswith(f"bubbleId:{cid}:")]
    assert len(bubbles) == 3
    text = json.loads(mac.value(bubbles[0]))["text"]
    assert "/Users/me/code/app/src/app.py" in text and "\\home" not in text
    assert (
        mac.value(f"ofsContent:{cid}:file:///Users/me/code/app/src/app.py") == "original file text"
    )
    blobs = [k for k in _keys(mac) if k.startswith("agentKv:blob:")]
    assert len(blobs) == 3
    assert any(k.startswith("composer.content.") for k in _keys(mac))


def _keys(fake):
    conn = fake.connect()
    try:
        return [r[0] for r in conn.execute("SELECT key FROM cursorDiskKV")]
    finally:
        conn.close()


def test_same_place_import_is_byte_identical(tmp_path):
    data = tmp_path / "data"
    a = FakeCursor(tmp_path / "a", host_os="windows")
    b = FakeCursor(tmp_path / "b", host_os="windows")
    ws = a.add_workspace(WSL_APP)
    b.add_workspace(WSL_APP)
    cid = a.add_chat(WSL_APP, ws)
    ctx_a = make_context(tmp_path, "a", a, data, links={WSL_APP.uri: KEY})
    ctx_b = make_context(tmp_path, "b", b, data, links={WSL_APP.uri: KEY})
    push(ctx_a)
    pull(ctx_b)
    for key in _keys(a):
        assert a.value(key) == b.value(key), key
    assert a.header_row(cid) == b.header_row(cid)


def test_agent_state_respects_window(pair):
    win, mac, win_ctx, mac_ctx, src_ws, _ = pair
    win.add_chat(WSL_APP, src_ws, updated=1)
    push(win_ctx, days=14)
    pull(mac_ctx)
    assert not [k for k in _keys(mac) if k.startswith("agentKv:blob:")]


def test_merge_outcomes(pair):
    win, mac, win_ctx, mac_ctx, src_ws, _ = pair
    cid = win.add_chat(WSL_APP, src_ws)
    push(win_ctx)
    pull(mac_ctx)

    plans, _ = pull(mac_ctx)
    assert plans == []

    win.add_bubble(cid)
    push(win_ctx)
    plans, report = pull(mac_ctx)
    assert [p.action for p in plans] == [UPDATE] and len(report.applied) == 1
    assert len([k for k in _keys(mac) if k.startswith(f"bubbleId:{cid}:")]) == 4

    mac.add_bubble(cid, "mac only")
    mac_ctx.state.imported.clear()
    plans, _ = pull(mac_ctx)
    assert [p.action for p in plans] == [SKIP]

    win.add_bubble(cid, "win only")
    push(win_ctx)
    plans, report = pull(mac_ctx)
    assert [p.action for p in plans] == [COPY]
    copy_id = plans[0].new_id
    copied = json.loads(mac.value(f"composerData:{copy_id}"))
    assert copied["composerId"] == copy_id and copied["name"].endswith("(from win)")
    assert mac.header_row(copy_id) is not None
    plans, _ = pull(mac_ctx)
    assert plans == []


def test_reindex_when_data_exists_but_header_missing(pair):
    win, mac, win_ctx, mac_ctx, src_ws, _ = pair
    cid = win.add_chat(WSL_APP, src_ws)
    push(win_ctx)
    pull(mac_ctx)
    conn = mac.connect()
    conn.execute("DELETE FROM composerHeaders WHERE composerId=?", (cid,))
    conn.commit()
    conn.close()
    mac_ctx.state.imported.clear()
    plans, _ = pull(mac_ctx)
    assert [p.action for p in plans] == [REINDEX]
    assert mac.header_row(cid) is not None


def test_global_chats_go_to_empty_window(pair):
    win, mac, win_ctx, mac_ctx, _, _ = pair
    cid = win.add_chat(None, "1775569113942", name="scratch")
    push(win_ctx)
    pull(mac_ctx)
    row = mac.header_row(cid)
    assert row[1] == "empty-window"
    assert json.loads(row[2])["workspaceIdentifier"] == {"id": "empty-window"}


def test_missing_checkout_is_skipped(tmp_path):
    data = tmp_path / "data"
    win = FakeCursor(tmp_path / "win", host_os="windows")
    mac = FakeCursor(tmp_path / "mac", host_os="macos")
    ws = win.add_workspace(WSL_APP)
    win.add_chat(WSL_APP, ws)
    push(make_context(tmp_path, "win", win, data, links={WSL_APP.uri: KEY}))
    plans, report = pull(make_context(tmp_path, "mac", mac, data))
    assert [p.action for p in plans] == [SKIP] and "no checkout" in plans[0].reason
    assert report.journal is None


def test_new_workspace_created_from_project_paths(tmp_path):
    data = tmp_path / "data"
    a = FakeCursor(tmp_path / "a", host_os="windows")
    b = FakeCursor(tmp_path / "b", host_os="windows")
    ws = a.add_workspace(WSL_APP)
    cid = a.add_chat(WSL_APP, ws)
    push(make_context(tmp_path, "a", a, data, links={WSL_APP.uri: KEY}))
    ctx_b = make_context(tmp_path, "b", b, data, project_paths={KEY: WSL_APP.uri})
    plans, report = pull(ctx_b)
    assert plans[0].target.workspace_id == ws and len(report.applied) == 1
    created = b.user / "workspaceStorage" / ws / "workspace.json"
    assert json.loads(created.read_text())["folder"] == WSL_APP.uri
    assert b.header_row(cid)[1] == ws


def test_undo_restores_previous_state(pair):
    win, mac, win_ctx, mac_ctx, src_ws, _ = pair
    before = set(_keys(mac))
    cid = win.add_chat(WSL_APP, src_ws)
    push(win_ctx)
    pull(mac_ctx)
    assert mac.header_row(cid) is not None
    journals = list_journals(mac_ctx.undo_dir)
    assert len(journals) == 1
    undo(journals[0])
    assert set(_keys(mac)) == before
    assert mac.header_row(cid) is None
    conn = mac.connect()
    version = conn.execute(
        "SELECT value FROM ItemTable WHERE key='composer.composerHeaders.version'"
    ).fetchone()[0]
    conn.close()
    assert version == "1000-5"


def test_guard_refuses_when_cursor_runs(pair, monkeypatch):
    win, mac, win_ctx, mac_ctx, src_ws, _ = pair
    win.add_chat(WSL_APP, src_ws)
    push(win_ctx)
    from cursor_roam.hosts.process import CursorProcess

    monkeypatch.setattr(
        "cursor_roam.chats.importer.processes_using", lambda d: [CursorProcess(42, None)]
    )
    with pytest.raises(RoamError, match="pid 42"):
        pull(mac_ctx)


@pytest.mark.parametrize("index", ["json", "workspace"])
def test_import_into_older_layouts(tmp_path, index):
    data = tmp_path / "data"
    win = FakeCursor(tmp_path / "win", host_os="windows")
    old = FakeCursor(tmp_path / "old", index=index, host_os="macos")
    ws = win.add_workspace(WSL_APP)
    dst = old.add_workspace(MAC_APP, ws_id="c" * 32)
    cid = win.add_chat(WSL_APP, ws)
    push(make_context(tmp_path, "win", win, data, links={WSL_APP.uri: KEY}))
    ctx = make_context(tmp_path, "old", old, data, links={MAC_APP.uri: KEY})
    _, report = pull(ctx)
    assert len(report.applied) == 1
    headers = {h.composer_id: h for h in ctx.install.headers()}
    assert headers[cid].workspace_id == dst


def test_incremental_push_skips_unchanged(pair):
    win, _, win_ctx, _, src_ws, _ = pair
    cid = win.add_chat(WSL_APP, src_ws)
    assert push(win_ctx).exported == [cid]
    again = push(win_ctx)
    assert again.exported == [] and again.unchanged == 1
    win.add_bubble(cid)
    assert push(win_ctx).exported == [cid]
