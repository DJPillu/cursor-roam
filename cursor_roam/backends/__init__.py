"""Ways to move the data directory between machines."""

from __future__ import annotations

from ..errors import RoamError
from ..settings import Config
from .folder import FolderBackend
from .git import GitBackend


def make_backend(config: Config) -> GitBackend | FolderBackend:
    if config.backend == "git":
        return GitBackend(config.data_path, config.remote)
    if config.backend == "folder":
        return FolderBackend(config.data_path)
    raise RoamError(f"Unknown backend {config.backend!r} in config.json (use 'git' or 'folder').")


__all__ = ["FolderBackend", "GitBackend", "make_backend"]
