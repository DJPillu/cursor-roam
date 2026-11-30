"""End-to-end CLI runs against synthetic Cursor profiles."""

import json

from cursor_roam import __version__
from cursor_roam.cli import main
from cursor_roam.identity.workspace_uri import local_location

from .conftest import FakeCursor


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out + out.err


def test_version_and_help(capsys):
    try:
        main(["--version"])
    except SystemExit:
        pass
    assert __version__ in capsys.readouterr().out
    assert main([]) == 0


def test_full_flow_between_two_machines(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("cursor_roam.workflows.processes_using", lambda d: [])
    monkeypatch.setattr("cursor_roam.cli.processes_using", lambda d: [])
    data = tmp_path / "shared"
    project = tmp_path / "work" / "app"
    (project / ".git").mkdir(parents=True)
    (project / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = git@github.com:me/app.git\n', encoding="utf-8"
    )
    from cursor_roam.hosts.platform import current_os

    loc = local_location(str(project), current_os())
    a = FakeCursor(tmp_path / "a", host_os=current_os())
    b = FakeCursor(tmp_path / "b", host_os=current_os())
    ws = a.add_workspace(loc)
    b.add_workspace(loc, ws_id="f" * 32)
    cid = a.add_chat(loc, ws, name="Port the parser")

    home_a, home_b = str(tmp_path / "roam-a"), str(tmp_path / "roam-b")
    code, out = run(
        capsys,
        "--home",
        home_a,
        "--cursor-user-dir",
        str(a.user),
        "init",
        "--folder",
        str(data),
        "--machine",
        "alpha",
    )
    assert code == 0 and "alpha" in out
    code, out = run(capsys, "--home", home_a, "--cursor-user-dir", str(a.user), "doctor")
    assert code == 0 and "table/v18 (supported)" in out and "1 local" in out
    code, out = run(capsys, "--home", home_a, "--cursor-user-dir", str(a.user), "workspaces")
    assert "github.com/me/app" in out
    code, out = run(capsys, "--home", home_a, "--cursor-user-dir", str(a.user), "list")
    assert "Port the parser" in out
    code, out = run(capsys, "--home", home_a, "--cursor-user-dir", str(a.user), "push")
    assert code == 0 and "exported 1 chat(s)" in out

    run(
        capsys,
        "--home",
        home_b,
        "--cursor-user-dir",
        str(b.user),
        "init",
        "--folder",
        str(data),
        "--machine",
        "beta",
    )
    code, out = run(capsys, "--home", home_b, "--cursor-user-dir", str(b.user), "pull", "--dry-run")
    assert code == 0 and "would be imported" in out and "Port the parser" in out
    code, out = run(capsys, "--home", home_b, "--cursor-user-dir", str(b.user), "sync")
    assert code == 0 and "imported 1 chat(s)" in out
    row = b.header_row(cid)
    assert row is not None and row[1] == "f" * 32
    assert json.loads(b.value(f"composerData:{cid}"))["name"] == "Port the parser"

    code, out = run(capsys, "--home", home_b, "--cursor-user-dir", str(b.user), "undo", "--list")
    assert "pull" in out
    code, out = run(capsys, "--home", home_b, "--cursor-user-dir", str(b.user), "undo")
    assert code == 0 and b.header_row(cid) is None


def test_errors_are_friendly(tmp_path, capsys):
    code, out = run(
        capsys, "--home", str(tmp_path / "h"), "--cursor-user-dir", str(tmp_path / "nope"), "push"
    )
    assert code == 2 and "cursor-roam init" in out
    code, out = run(
        capsys, "--home", str(tmp_path / "h"), "--cursor-user-dir", str(tmp_path / "nope"), "doctor"
    )
    assert code == 2 and "No Cursor data found" in out
