"""Everything a command needs, assembled from the CLI flags and ``~/.cursor-roam``."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from .errors import RoamError
from .hosts.platform import resolve_user_dir
from .identity.project import ProjectResolver
from .settings import Config, Secrets, State, default_machine_name, roam_home
from .store.install import CursorInstall


@dataclass
class Context:
    home: Path
    config: Config
    initialized: bool
    install: CursorInstall

    @cached_property
    def state(self) -> State:
        return State(self.home / "state.json")

    @cached_property
    def secrets(self) -> Secrets:
        return Secrets(self.home / "secrets.json")

    @cached_property
    def resolver(self) -> ProjectResolver:
        return ProjectResolver(self.config, self.state, self.install.host_os)

    @property
    def machine(self) -> str:
        return self.config.machine

    @property
    def undo_dir(self) -> Path:
        return self.home / "undo"

    def require_init(self) -> None:
        if not self.initialized:
            raise RoamError(
                "cursor-roam is not set up on this machine yet. Run `cursor-roam init`."
            )

    @cached_property
    def store(self):
        from .datastore import DataStore

        self.require_init()
        return DataStore(self.config.data_path)

    @cached_property
    def backend(self):
        from .backends import make_backend

        self.require_init()
        return make_backend(self.config)

    def save_state(self) -> None:
        if self.initialized:
            self.state.save()


def load_context(user_dir: str | None = None, home: str | None = None) -> Context:
    roam = Path(home).expanduser() if home else roam_home()
    config = Config.load(roam)
    initialized = config is not None
    if config is None:
        config = Config(machine=default_machine_name(), data_dir=str(roam / "data"))
    install = CursorInstall(resolve_user_dir(user_dir or config.cursor_user_dir))
    return Context(roam, config, initialized, install)
