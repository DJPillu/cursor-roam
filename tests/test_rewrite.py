import json

from cursor_roam.identity.rewrite import Mapping, PathMapper, transform_text_value
from cursor_roam.identity.workspace_uri import local_location, parse_uri, wsl_location

WSL_SRC = wsl_location("ubuntu", "/home/me/app")
MAC_DST = local_location("/Users/me/code/app", "macos")
WIN_SRC = local_location("C:\\Users\\me\\app", "windows")


def wsl_to_mac() -> PathMapper:
    return PathMapper([Mapping(WSL_SRC, MAC_DST)], "windows", "macos")


def test_uri_object_rewritten_with_scheme_and_authority():
    obj = WSL_SRC.child("src/main.py").uri_obj("windows")
    new = wsl_to_mac().rewrite({"uri": obj})["uri"]
    assert new == {
        "$mid": 1,
        "fsPath": "/Users/me/code/app/src/main.py",
        "external": "file:///Users/me/code/app/src/main.py",
        "path": "/Users/me/code/app/src/main.py",
        "scheme": "file",
    }


def test_strings_rewritten_in_every_spelling():
    mapper = wsl_to_mac()
    assert (
        mapper.rewrite_str("see \\home\\me\\app\\src\\a.py now")
        == "see /Users/me/code/app/src/a.py now"
    )
    assert mapper.rewrite_str("cd /home/me/app/src && ls") == "cd /Users/me/code/app/src && ls"
    assert (
        mapper.rewrite_str("vscode-remote://wsl%2Bubuntu/home/me/app/x%20y.py")
        == "file:///Users/me/code/app/x%20y.py"
    )
    assert (
        mapper.rewrite_str("vscode-remote://wsl+Ubuntu/home/me/app") == "file:///Users/me/code/app"
    )


def test_prefix_boundary_respected():
    mapper = wsl_to_mac()
    assert mapper.rewrite_str("/home/me/app2/x") == "/home/me/app2/x"
    assert mapper.rewrite_str("/home/me/application") == "/home/me/application"


def test_windows_to_mac_and_back():
    to_mac = PathMapper([Mapping(WIN_SRC, MAC_DST)], "windows", "macos")
    assert to_mac.rewrite_str("C:\\Users\\me\\app\\src\\a.py") == "/Users/me/code/app/src/a.py"
    assert to_mac.rewrite_str("c:/users/me/app/src") == "/Users/me/code/app/src"
    assert to_mac.rewrite_str("file:///c%3A/Users/me/app/a.py") == "file:///Users/me/code/app/a.py"
    back = PathMapper([Mapping(MAC_DST, WIN_SRC)], "macos", "windows")
    assert back.rewrite_str("/Users/me/code/app/src/a.py") == "c:\\Users\\me\\app\\src\\a.py"
    obj = back.rewrite(MAC_DST.child("a.py").uri_obj("macos"))
    assert obj["fsPath"] == "c:\\Users\\me\\app\\a.py" and obj["_sep"] == 1
    assert obj["external"] == "file:///c%3A/Users/me/app/a.py"


def test_skip_keys_and_identity():
    mapper = wsl_to_mac()
    value = {"conversationState": "~/home/me/app", "text": "/home/me/app"}
    assert mapper.rewrite(value) == {
        "conversationState": "~/home/me/app",
        "text": "/Users/me/code/app",
    }
    same = PathMapper([Mapping(WSL_SRC, WSL_SRC)], "windows", "windows")
    assert same.identity


def test_root_workspaces_are_never_mapped():
    root = parse_uri("vscode-remote://wsl%2Bubuntu/")
    assert PathMapper([Mapping(root, MAC_DST)], "windows", "macos").identity


def test_transform_text_value_applies_replacements_and_edit():
    data = json.dumps({"composerId": "old-id", "path": "/home/me/app/x"}).encode()
    out = transform_text_value(
        data, wsl_to_mac(), {"old-id": "new-id"}, edit=lambda v: {**v, "extra": True}
    )
    assert json.loads(out) == {
        "composerId": "new-id",
        "path": "/Users/me/code/app/x",
        "extra": True,
    }
    assert (
        transform_text_value(b"not json /home/me/app", wsl_to_mac(), {})
        == b"not json /Users/me/code/app"
    )
    assert transform_text_value(data, None, {}) is data
