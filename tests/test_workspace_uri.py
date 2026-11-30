import hashlib

import pytest

from cursor_roam.identity.workspace_ids import workspace_storage_id
from cursor_roam.identity.workspace_uri import (
    CONTAINER,
    LOCAL,
    SSH,
    WSL,
    format_uri,
    local_location,
    parse_uri,
    parse_uri_obj,
    wsl_location,
)

REAL_URIS = [
    "file:///c%3A/Users/rujul/Documents/Notes",
    "vscode-remote://wsl%2Bubuntu/home/rujul/xAI/leaderboard",
    "vscode-remote://ssh-remote%2Brasppy/home/rujul",
    "vscode-remote://ssh-remote%2B7b22686f73744e616d65223a226d6163227d/Users/rujul/xAI/leaderboard",
    "vscode-remote://dev-container%2B7b2273657474696e6754797065223a22636f6e7461696e6572222c22636f6e7461696e65724964223a22333232376361333534313037227d@wsl%2Bubuntu/testbed/zed-base",
    "file://wsl.localhost/Ubuntu/home/rujul/swe-arena",
    "file:///Users/me/My%20Project",
]


@pytest.mark.parametrize("uri", REAL_URIS)
def test_format_round_trips_cursor_uris(uri):
    loc = parse_uri(uri)
    assert format_uri(loc.scheme, loc.authority, loc.path) == uri


def test_classification():
    assert parse_uri(REAL_URIS[0]).kind == LOCAL
    assert parse_uri(REAL_URIS[0]).inner_path == "c:/Users/rujul/Documents/Notes"
    wsl = parse_uri(REAL_URIS[1])
    assert (wsl.kind, wsl.host, wsl.inner_path) == (WSL, "ubuntu", "/home/rujul/xAI/leaderboard")
    assert parse_uri(REAL_URIS[2]).host == "rasppy"
    mac = parse_uri(REAL_URIS[3])
    assert (mac.kind, mac.host) == (SSH, "mac")
    container = parse_uri(REAL_URIS[4])
    assert container.kind == CONTAINER and container.inner_path == "/testbed/zed-base"
    unc = parse_uri(REAL_URIS[5])
    assert (unc.kind, unc.host, unc.inner_path) == (WSL, "Ubuntu", "/home/rujul/swe-arena")


def test_same_place_across_wsl_spellings():
    assert parse_uri(REAL_URIS[5]).same_place(wsl_location("Ubuntu", "/home/rujul/swe-arena"))
    assert not parse_uri(REAL_URIS[5]).same_place(wsl_location("Ubuntu", "/home/rujul/other"))


def test_fs_path_depends_on_host_os():
    wsl = parse_uri(REAL_URIS[1])
    assert wsl.fs_path("windows") == "\\home\\rujul\\xAI\\leaderboard"
    assert wsl.fs_path("macos") == "/home/rujul/xAI/leaderboard"
    win = parse_uri(REAL_URIS[0])
    assert win.fs_path("windows") == "c:\\Users\\rujul\\Documents\\Notes"
    assert (
        parse_uri(REAL_URIS[5]).fs_path("windows")
        == "\\\\wsl.localhost\\Ubuntu\\home\\rujul\\swe-arena"
    )


def test_uri_obj_matches_cursor_shape():
    obj = parse_uri(REAL_URIS[1]).uri_obj("windows")
    assert obj == {
        "$mid": 1,
        "fsPath": "\\home\\rujul\\xAI\\leaderboard",
        "_sep": 1,
        "external": REAL_URIS[1],
        "path": "/home/rujul/xAI/leaderboard",
        "scheme": "vscode-remote",
        "authority": "wsl+ubuntu",
    }
    assert parse_uri_obj(obj).same_place(parse_uri(REAL_URIS[1]))


def test_local_location_builders():
    assert local_location("C:\\Users\\me\\proj", "windows").uri == "file:///c%3A/Users/me/proj"
    assert local_location("/Users/me/proj", "macos").uri == "file:///Users/me/proj"
    assert wsl_location("Ubuntu", "/home/me/x").uri == "vscode-remote://wsl%2Bubuntu/home/me/x"


def test_remote_workspace_ids_are_md5_of_uri():
    loc = parse_uri(REAL_URIS[1])
    assert workspace_storage_id(loc, "windows") == "318110f6de076657afd52e05b31aedaa"
    assert workspace_storage_id(loc, "macos") == hashlib.md5(REAL_URIS[1].encode()).hexdigest()


def test_root_detection():
    assert parse_uri("vscode-remote://wsl%2Bubuntu/").is_root
    assert not parse_uri(REAL_URIS[1]).is_root
