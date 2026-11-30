"""Use a folder that something else syncs (OneDrive, iCloud Drive, Dropbox, Syncthing)."""

from __future__ import annotations

from pathlib import Path


class FolderBackend:
    name = "folder"

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)

    def init(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def pull(self) -> None:
        """Nothing to do: the folder is kept current by the sync client."""

    def publish(self, message: str) -> None:
        """Nothing to do: the sync client uploads new files on its own."""

    def describe(self) -> str:
        return f"folder {self.data_dir}"
