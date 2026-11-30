import json
from pathlib import Path

import pytest

from cursor_roam.config_sync.manifest import Root
from cursor_roam.config_sync.overlays import Overlay, apply_overlay, deep_merge, strip_overlay
from cursor_roam.config_sync.secrets import restore, scrub_mcp
from cursor_roam.config_sync.sync import ConfigSync

from .conftest import FakeCursor, make_context

MCP = {
    "mcpServers": {
        "github": {
            "command": "npx",
            "args": [
                "-y",
                "@modelcontextprotocol/server-github",
                "--token",
                "ghp_abcdefghijklmnop1234567890",
            ],
            "env": {
                "GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_abcdefghijklmnop1234567890",
                "LOG_LEVEL": "info",
            },
        },
        "remote": {
            "url": "https://mcp.example.com/sse?api_key=sk-123456&team=core",
            "headers": {"Authorization": "Bearer abc"},
        },
    }
}


def test_scrub_and_restore_mcp():
    data, found = scrub_mcp(json.loads(json.dumps(MCP)))
    gh = data["mcpServers"]["github"]
    assert (
        gh["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"]
        == "${secret:github.env.GITHUB_PERSONAL_ACCESS_TOKEN}"
    )
    assert gh["env"]["LOG_LEVEL"] == "info"
    assert gh["args"][3] == "${secret:github.args.token}"
    remote = data["mcpServers"]["remote"]
    assert "sk-123456" not in remote["url"] and "team=core" in remote["url"]
    assert remote["headers"]["Authorization"] == "${secret:remote.headers.Authorization}"
    assert "ghp_" not in json.dumps(data)
    restored, missing = restore(data, found)
    assert restored == MCP and missing == []
    _, missing = restore(data, {})
    assert "github.env.GITHUB_PERSONAL_ACCESS_TOKEN" in missing


def test_overlay_merge_and_strip():
    base = {"mcpServers": {"shared": {"command": "a"}}}
    overlay = Overlay(["mcpServers.win"], {"mcpServers": {"win": {"command": "C:\\tool.exe"}}})
    merged = apply_overlay(base, overlay)
    assert set(merged["mcpServers"]) == {"shared", "win"}
    local = {"mcpServers": {"shared": {"command": "b"}, "win": {"command": "C:\\new.exe"}}}
    assert strip_overlay(local, overlay, base) == {"mcpServers": {"shared": {"command": "b"}}}
    assert strip_overlay(local, overlay, None) == {"mcpServers": {"shared": {"command": "b"}}}
    assert deep_merge({"a": 1, "b": 2}, {"b": None}) == {"a": 1}


class Machine:
    def __init__(self, tmp: Path, name: str, data: Path, monkeypatch):
        self.home = tmp / f"{name}-userhome"
        self.home.mkdir()
        self.monkeypatch = monkeypatch
        self.fake = FakeCursor(tmp / f"{name}-cursor")
        self.ctx = make_context(tmp, name, self.fake, data)
        self.ctx.config.config_sync.wsl_homes = False

    def sync(self, os_name: str | None = None) -> ConfigSync:
        self.monkeypatch.setenv("HOME", str(self.home))
        self.monkeypatch.setenv("USERPROFILE", str(self.home))
        sync = ConfigSync(self.ctx)
        if os_name:
            sync.roots = [Root("home", "home", self.home, os_name)]
        return sync

    def write(self, rel: str, text: str) -> Path:
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def read(self, rel: str) -> str:
        return (self.home / rel).read_text(encoding="utf-8")


@pytest.fixture
def machines(tmp_path, monkeypatch):
    data = tmp_path / "data"
    return Machine(tmp_path, "a", data, monkeypatch), Machine(tmp_path, "b", data, monkeypatch)


def test_push_pull_update_and_secrets(machines):
    a, b = machines
    a.write(".cursor/skills/review/SKILL.md", "# Review\n")
    mcp = json.loads(json.dumps(MCP))
    mcp["mcpServers"]["local"] = {"command": str(a.home / "bin" / "server")}
    a.write(".cursor/mcp.json", json.dumps(mcp))
    pushed = a.sync().push()
    assert set(pushed) == {"home/.cursor/skills/review/SKILL.md", "home/.cursor/mcp.json"}
    stored = a.ctx.store.config_manifest("a")["files"]["home/.cursor/mcp.json"]["o"]
    text = a.ctx.store.get(stored).decode()
    assert "ghp_" not in text and "${userHome}" in text and str(a.home) not in text
    assert a.ctx.secrets.values["github.env.GITHUB_PERSONAL_ACCESS_TOKEN"].startswith("ghp_")

    applied = b.sync().pull()
    assert "home/.cursor/skills/review/SKILL.md" in applied
    assert b.read(".cursor/skills/review/SKILL.md") == "# Review\n"
    assert "${secret:github.env.GITHUB_PERSONAL_ACCESS_TOKEN}" in b.read(".cursor/mcp.json")

    b.ctx.secrets.values.update(a.ctx.secrets.values)
    b.sync().pull()
    assert "ghp_abcdefghijklmnop1234567890" in b.read(".cursor/mcp.json")

    a.write(".cursor/skills/review/SKILL.md", "# Review v2\n")
    a.sync().push()
    b.sync().pull()
    assert b.read(".cursor/skills/review/SKILL.md") == "# Review v2\n"


def test_conflict_keeps_local_and_saves_incoming(machines):
    a, b = machines
    a.write(".cursor/rules/style.mdc", "v1")
    a.sync().push()
    b.sync().pull()
    a.write(".cursor/rules/style.mdc", "from a")
    a.sync().push()
    b.write(".cursor/rules/style.mdc", "from b")
    b.sync().pull()
    assert b.read(".cursor/rules/style.mdc") == "from b"
    assert b.read(".cursor/rules/style.mdc.roam-conflict-a") == "from a"


def test_deletion_propagates_when_unchanged(machines):
    a, b = machines
    a.write(".cursor/commands/deploy.md", "deploy")
    a.sync().push()
    b.sync().pull()
    (a.home / ".cursor/commands/deploy.md").unlink()
    a.sync().push()
    b.sync().pull()
    assert not (b.home / ".cursor/commands/deploy.md").exists()


def test_os_only_key_stays_on_its_os(machines):
    a, b = machines
    mcp = {"mcpServers": {"shared": {"command": "uvx"}, "winonly": {"command": "C:\\tools\\x.exe"}}}
    a.write(".cursor/mcp.json", json.dumps(mcp))
    a.sync("windows").os_only("home/.cursor/mcp.json", "mcpServers.winonly")
    a.sync("windows").push()
    stored = a.ctx.store.config_manifest("a")["files"]["home/.cursor/mcp.json"]["o"]
    assert "winonly" not in a.ctx.store.get(stored).decode()
    b.sync("macos").pull()
    assert set(json.loads(b.read(".cursor/mcp.json"))["mcpServers"]) == {"shared"}
