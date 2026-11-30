"""Find WSL distributions and reach their files from Windows (``\\\\wsl.localhost``)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .platform import WINDOWS, current_os, is_wsl

INFRA_DISTROS = frozenset(
    {
        "docker-desktop",
        "docker-desktop-data",
        "rancher-desktop",
        "rancher-desktop-data",
        "podman-machine-default",
    }
)


@dataclass(frozen=True)
class Distro:
    name: str
    default_uid: int = 1000

    def path(self, posix_path: str = "/") -> Path:
        """How this machine reaches ``posix_path`` inside the distro."""
        if is_wsl() and os.environ.get("WSL_DISTRO_NAME", "").casefold() == self.name.casefold():
            return Path(posix_path)
        tail = posix_path.lstrip("/").replace("/", "\\")
        return Path(f"\\\\wsl.localhost\\{self.name}\\{tail}")

    def home(self) -> str | None:
        return _distro_home(self.name, self.default_uid)


@cache
def _distro_home(name: str, uid: int) -> str | None:
    if is_wsl() and os.environ.get("WSL_DISTRO_NAME", "").casefold() == name.casefold():
        return str(Path.home())
    try:
        text = Distro(name, uid).path("/etc/passwd").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) >= 6 and parts[2] == str(uid):
            return parts[5]
    return None


@cache
def list_distros(include_infra: bool = False) -> tuple[Distro, ...]:
    if is_wsl():
        name = os.environ.get("WSL_DISTRO_NAME")
        return (Distro(name, os.getuid()),) if name else ()
    if current_os() != WINDOWS:
        return ()
    import winreg

    distros = []
    try:
        root = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss"
        )
    except OSError:
        return ()
    with root:
        index = 0
        while True:
            try:
                sub = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            try:
                with winreg.OpenKey(root, sub) as key:
                    name = winreg.QueryValueEx(key, "DistributionName")[0]
                    try:
                        uid = int(winreg.QueryValueEx(key, "DefaultUid")[0])
                    except OSError:
                        uid = 1000
            except OSError:
                continue
            if include_infra or name.casefold() not in INFRA_DISTROS:
                distros.append(Distro(name, uid))
    return tuple(distros)


def find_distro(name: str | None) -> Distro | None:
    if not name:
        return None
    for distro in list_distros(include_infra=True):
        if distro.name.casefold() == name.casefold():
            return distro
    if current_os() == WINDOWS:
        return Distro(name)
    return None
