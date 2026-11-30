"""Compute the ``workspaceStorage`` folder id Cursor uses for a workspace.

Cursor inherits VS Code's rule:

* remote URIs (WSL, SSH, containers): ``md5(uri)``
* local folders: ``md5(fsPath + salt)`` where the salt is the folder's birth time in
  milliseconds on Windows and macOS, and its inode number on Linux.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from ..hosts.platform import LINUX, MACOS, current_os
from .workspace_uri import Location


def _salt(st: os.stat_result, host_os: str) -> str:
    if host_os == LINUX:
        return str(st.st_ino)
    if host_os == MACOS:
        return str(int(st.st_birthtime * 1000))
    ns = getattr(st, "st_birthtime_ns", None)
    if ns is None:
        ns = st.st_ctime_ns  # creation time on Windows before Python 3.12
    return str(ns // 1_000_000)


def workspace_storage_id(loc: Location, host_os: str, native: Path | None = None) -> str | None:
    if loc.scheme != "file":
        return hashlib.md5(loc.uri.encode("utf-8")).hexdigest()
    if host_os != current_os():
        return None
    fs_path = loc.fs_path(host_os)
    try:
        st = os.stat(native or fs_path)
    except OSError:
        return None
    salt = _salt(st, host_os)
    if salt == "0":
        salt = ""
    return hashlib.md5((fs_path + salt).encode("utf-8")).hexdigest()
