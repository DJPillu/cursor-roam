from pathlib import Path

import pytest

from cursor_roam.identity.project import (
    find_git_config,
    normalize_remote,
    parse_git_remotes,
    project_slug,
    read_remote,
)


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:DJPillu/dotfiles.git",
        "https://github.com/djpillu/dotfiles",
        "https://github.com/DJPillu/dotfiles.git/",
        "ssh://git@github.com/DJPillu/dotfiles.git",
        "ssh://git@github.com:22/DJPillu/dotfiles",
    ],
)
def test_normalize_remote_variants(url):
    assert normalize_remote(url) == "github.com/djpillu/dotfiles"


def test_normalize_self_hosted_and_local():
    assert normalize_remote("git@ssh.nova.teachx.ai:teachxai/leaderboard.git") == (
        "ssh.nova.teachx.ai/teachxai/leaderboard"
    )
    assert normalize_remote("/srv/git/project.git") == "path/project"
    assert normalize_remote("C:/repos/project") == "path/project"


def test_slug():
    assert project_slug("github.com/djpillu/dotfiles") == "github.com-djpillu-dotfiles"


GIT_CONFIG = """[core]
\trepositoryformatversion = 0
[remote "upstream"]
\turl = https://github.com/other/repo.git
[remote "origin"]
\turl = git@github.com:me/repo.git
\tfetch = +refs/heads/*:refs/remotes/origin/*
"""


def test_parse_git_remotes():
    remotes = parse_git_remotes(GIT_CONFIG)
    assert remotes == {
        "upstream": "https://github.com/other/repo.git",
        "origin": "git@github.com:me/repo.git",
    }


def _repo(path: Path, config: str = GIT_CONFIG) -> Path:
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "config").write_text(config, encoding="utf-8")
    return path


def test_read_remote_prefers_origin(tmp_path):
    repo = _repo(tmp_path / "repo")
    assert read_remote(repo) == "git@github.com:me/repo.git"


def test_worktree_gitdir_and_commondir(tmp_path):
    main = _repo(tmp_path / "main")
    wt_git = main / ".git" / "worktrees" / "feature"
    wt_git.mkdir(parents=True)
    (wt_git / "commondir").write_text("../..\n", encoding="utf-8")
    worktree = tmp_path / "feature"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {wt_git}\n", encoding="utf-8")
    assert read_remote(worktree) == "git@github.com:me/repo.git"


def test_does_not_climb_into_home_repo(tmp_path):
    home = _repo(tmp_path / "home" / "me")
    project = home / "notes"
    project.mkdir()
    assert find_git_config(project, "/home/me/notes") is None
    assert find_git_config(home, "/home/me") is not None
