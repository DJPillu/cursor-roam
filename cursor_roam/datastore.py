"""Layout of the synced data directory (a git working tree or a synced folder).

::

    format.json
    objects/<aa>/<sha256>.gz                  content-addressed values (immutable, deduplicated)
    machines/<machine>/machine.json           who pushed, from which OS / Cursor version
    machines/<machine>/chats/index.json       one-line summary per chat (fast pull planning)
    machines/<machine>/chats/<project>/<id>.json   chat manifest: keys -> object ids
    machines/<machine>/config.json            config-sync manifest
    overlays/<os>/<path>                      per-OS JSON overlays for synced config files

Each machine only ever writes inside its own ``machines/<machine>`` folder and adds new
immutable objects, so two machines pushing at the same time never produce git conflicts.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .settings import write_json_atomic

FORMAT = 1

_README = """# cursor-roam data

This repository is written by [cursor-roam](https://github.com/DJPillu/cursor-roam).
It contains your Cursor chat history (prompts, AI responses, file paths, tool output) and
synced Cursor config. **Keep it private.** Secrets found in `mcp.json` are replaced with
placeholders before they are stored here.
"""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class DataStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.machines_dir = self.root / "machines"
        self.objects_written = 0
        self.bytes_written = 0

    def init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fmt = self.root / "format.json"
        if not fmt.exists():
            write_json_atomic(fmt, {"format": FORMAT})
        attrs = self.root / ".gitattributes"
        if not attrs.exists():
            attrs.write_text("*.gz binary -delta\n*.json text eol=lf\n", encoding="utf-8")
        readme = self.root / "README.md"
        if not readme.exists():
            readme.write_text(_README, encoding="utf-8")

    def check_format(self) -> None:
        from .errors import RoamError

        try:
            fmt = json.loads((self.root / "format.json").read_text(encoding="utf-8"))["format"]
        except (OSError, ValueError, KeyError):
            return
        if fmt > FORMAT:
            raise RoamError(
                f"The sync data uses format {fmt}, newer than this cursor-roam understands "
                f"({FORMAT}). Upgrade with `uv tool upgrade cursor-roam`."
            )

    # objects -----------------------------------------------------------------

    def object_path(self, sha: str) -> Path:
        return self.objects / sha[:2] / f"{sha}.gz"

    def has(self, sha: str) -> bool:
        return self.object_path(sha).is_file()

    def put(self, data: bytes, sha: str | None = None) -> str:
        sha = sha or sha256(data)
        path = self.object_path(sha)
        if not path.is_file():
            packed = gzip.compress(data, compresslevel=6, mtime=0)
            _atomic_write(path, packed)
            self.objects_written += 1
            self.bytes_written += len(packed)
        return sha

    def get(self, sha: str) -> bytes:
        return gzip.decompress(self.object_path(sha).read_bytes())

    # machines ----------------------------------------------------------------

    def machine_dir(self, machine: str) -> Path:
        return self.machines_dir / machine

    def machines(self) -> list[str]:
        if not self.machines_dir.is_dir():
            return []
        return sorted(p.name for p in self.machines_dir.iterdir() if p.is_dir())

    def machine_info(self, machine: str) -> dict:
        return self._read(self.machine_dir(machine) / "machine.json") or {}

    def write_machine_info(self, machine: str, info: dict) -> None:
        write_json_atomic(self.machine_dir(machine) / "machine.json", info)

    # chats -------------------------------------------------------------------

    def manifest_path(self, machine: str, slug: str, composer_id: str) -> Path:
        return self.machine_dir(machine) / "chats" / slug / f"{composer_id}.json"

    def write_manifest(self, machine: str, slug: str, manifest: dict) -> Path:
        path = self.manifest_path(machine, slug, manifest["composerId"])
        write_json_atomic(path, manifest, indent=1)
        return path

    def read_manifest(self, machine: str, slug: str, composer_id: str) -> dict | None:
        return self._read(self.manifest_path(machine, slug, composer_id))

    def chat_index(self, machine: str) -> dict[str, dict]:
        return self._read(self.machine_dir(machine) / "chats" / "index.json") or {}

    def write_chat_index(self, machine: str, index: dict[str, dict]) -> None:
        write_json_atomic(
            self.machine_dir(machine) / "chats" / "index.json",
            dict(sorted(index.items())),
            indent=1,
        )

    def iter_chat_indexes(self) -> Iterator[tuple[str, dict[str, dict]]]:
        for machine in self.machines():
            yield machine, self.chat_index(machine)

    # config ------------------------------------------------------------------

    def config_manifest(self, machine: str) -> dict:
        return self._read(self.machine_dir(machine) / "config.json") or {}

    def write_config_manifest(self, machine: str, manifest: dict) -> None:
        write_json_atomic(self.machine_dir(machine) / "config.json", manifest, indent=1)

    def overlay_path(self, os_name: str, relpath: str) -> Path:
        return self.root / "overlays" / os_name / relpath

    @staticmethod
    def _read(path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
