import json
import sqlite3

import pytest

from cursor_roam.hosts.process import (
    CursorProcess,
    is_main_process,
    parse_powershell_json,
    parse_ps_output,
)
from cursor_roam.store.schema import detect

from .conftest import FakeCursor


@pytest.mark.parametrize("index", ["table", "json", "workspace"])
def test_detect_index_layout(tmp_path, index):
    fake = FakeCursor(tmp_path, index=index)
    fake.add_chat(None, "empty-window")
    conn = sqlite3.connect(fake.global_db)
    info = detect(conn, "3.32.10")
    assert info.index == index
    assert info.composer_version == 18
    assert info.writable


def test_unknown_and_newer_layouts_are_read_only(tmp_path):
    conn = sqlite3.connect(tmp_path / "x.db")
    conn.execute("CREATE TABLE something (a)")
    assert not detect(conn).writable
    fake = FakeCursor(tmp_path / "f")
    db = sqlite3.connect(fake.global_db)
    db.execute("INSERT INTO cursorDiskKV VALUES ('composerData:x', ?)", (json.dumps({"_v": 99}),))
    db.commit()
    info = detect(db)
    assert not info.writable and "newer" in info.problems[0]


def test_main_process_filter():
    assert is_main_process('"C:\\Program Files\\cursor\\Cursor.exe"')
    assert not is_main_process("Cursor.exe --type=renderer")
    assert not is_main_process(
        "Cursor.exe --dns-result-order=ipv4first c:\\x\\cursor\\resources\\app\\extensions\\a\\dist\\gitWorker.js"
    )


def test_parse_powershell_json_single_and_list():
    one = json.dumps({"ProcessId": 5, "CommandLine": "Cursor.exe --user-data-dir=C:\\sb"})
    assert parse_powershell_json(one)[0].user_data_dir == "C:\\sb"
    many = json.dumps(
        [
            {"ProcessId": 1, "CommandLine": "Cursor.exe"},
            {"ProcessId": 2, "CommandLine": "Cursor.exe --type=gpu-process"},
            {"ProcessId": 3, "CommandLine": None},
        ]
    )
    assert [p.pid for p in parse_powershell_json(many)] == [1, 3]


def test_parse_ps_output():
    mac = (
        "  10 /Applications/Cursor.app/Contents/MacOS/Cursor\n"
        "  11 /Applications/Cursor.app/Contents/Frameworks/Cursor Helper (Renderer).app/x --type=renderer\n"
    )
    assert [p.pid for p in parse_ps_output(mac, "macos")] == [10]
    linux = (
        "20 /usr/share/cursor/cursor --user-data-dir /tmp/sb\n"
        "21 /usr/share/cursor/cursor --type=zygote\n"
        "22 /usr/bin/python3 /home/me/.local/bin/cursor-roam sync\n"
    )
    procs = parse_ps_output(linux, "linux")
    assert [p.pid for p in procs] == [20]
    assert procs[0].user_data_dir == "/tmp/sb"
    assert CursorProcess(1, 'x --user-data-dir "C:\\a b"').user_data_dir == "C:\\a b"
