"""Sync the data directory through a (private) git remote."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from ..errors import RoamError

BRANCH = "main"


class GitBackend:
    name = "git"

    def __init__(self, data_dir: Path, remote: str | None):
        self.data_dir = Path(data_dir)
        self.remote = remote
        self._identity: list[str] | None = None

    def _run(self, *args: str, check: bool = True, cwd: bool = True) -> subprocess.CompletedProcess:
        if shutil.which("git") is None:
            raise RoamError("git is not installed or not on PATH.")
        cmd = ["git"]
        if cwd:
            cmd += ["-C", str(self.data_dir)]
        cmd += self._identity_args() + list(args)
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RoamError(f"`git {' '.join(args)}` failed:\n{detail}")
        return result

    def _identity_args(self) -> list[str]:
        if self._identity is None:
            name = subprocess.run(
                ["git", "config", "--global", "user.name"], capture_output=True, text=True
            ).stdout.strip()
            self._identity = (
                []
                if name
                else ["-c", "user.name=cursor-roam", "-c", "user.email=cursor-roam@localhost"]
            )
        return self._identity

    def _configure(self) -> None:
        self._run("config", "core.autocrlf", "false")
        self._run("config", "core.longpaths", "true")
        self._run("config", "gc.auto", "0")

    def init(self) -> None:
        if (self.data_dir / ".git").exists():
            if self.remote:
                remotes = self._run("remote").stdout.split()
                verb = "set-url" if "origin" in remotes else "add"
                self._run("remote", verb, "origin", self.remote)
            self._configure()
            return
        empty = not self.data_dir.exists() or not any(self.data_dir.iterdir())
        if self.remote and empty:
            self.data_dir.parent.mkdir(parents=True, exist_ok=True)
            self._run("clone", self.remote, str(self.data_dir), cwd=False)
            if not self._has_head():
                self._run("checkout", "-B", BRANCH)
        else:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self._run("init", "-b", BRANCH)
            if self.remote:
                self._run("remote", "add", "origin", self.remote)
        self._configure()

    def _has_head(self) -> bool:
        return self._run("rev-parse", "--verify", "HEAD", check=False).returncode == 0

    def _remote_branch(self) -> bool:
        return self._run("rev-parse", "--verify", f"origin/{BRANCH}", check=False).returncode == 0

    def commit_all(self, message: str) -> bool:
        self._run("add", "-A")
        if self._run("diff", "--cached", "--quiet", check=False).returncode == 0:
            return False
        self._run("commit", "-q", "-m", message)
        return True

    def pull(self) -> None:
        if not self.remote:
            return
        self._run("fetch", "-q", "origin")
        if not self._remote_branch():
            return
        self.commit_all("cursor-roam: save local changes")
        if not self._has_head():
            self._run("checkout", "-q", "-B", BRANCH, f"origin/{BRANCH}")
            return
        if self._run("rebase", "-q", f"origin/{BRANCH}", check=False).returncode != 0:
            self._run("rebase", "--abort", check=False)
            merged = self._run("merge", "-q", "--no-edit", f"origin/{BRANCH}", check=False)
            if merged.returncode != 0:
                self._run("merge", "--abort", check=False)
                raise RoamError(
                    f"Could not merge remote changes in {self.data_dir}. Resolve it with git "
                    "there, then retry."
                )

    def publish(self, message: str) -> None:
        self.commit_all(message)
        if not self.remote or not self._has_head():
            return
        for _ in range(3):
            pushed = self._run("push", "-q", "-u", "origin", f"HEAD:{BRANCH}", check=False)
            if pushed.returncode == 0:
                return
            if "rejected" in pushed.stderr or "fetch first" in pushed.stderr:
                self.pull()
                continue
            raise RoamError(f"git push failed:\n{pushed.stderr.strip()}")
        raise RoamError("git push kept being rejected; another machine may be pushing. Retry.")

    def describe(self) -> str:
        return f"git {self.remote or '(no remote: local only)'} -> {self.data_dir}"
