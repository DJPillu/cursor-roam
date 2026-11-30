"""Parse and format the workspace URIs Cursor stores, following VS Code's ``URI`` rules.

Cursor (like VS Code) identifies a workspace by a URI string such as::

    file:///c%3A/Users/me/project                    Windows folder
    file:///Users/me/project                         macOS/Linux folder
    file://wsl.localhost/Ubuntu/home/me/project      WSL folder opened as a Windows path
    vscode-remote://wsl%2Bubuntu/home/me/project     WSL remote window
    vscode-remote://ssh-remote%2B<host>/home/me/x    SSH remote window (host may be hex JSON)
    vscode-remote://dev-container%2B<hex>@wsl%2Bubuntu/workspace
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

from ..hosts.platform import WINDOWS

LOCAL = "local"
WSL = "wsl"
SSH = "ssh"
CONTAINER = "container"
REMOTE = "remote"

_DRIVE_URI_PATH = re.compile(r"^/([A-Za-z]):(.*)$")
_CONTAINER_RESOLVERS = frozenset({"dev-container", "attached-container", "k8s-container"})


def format_uri(scheme: str, authority: str, path: str) -> str:
    """Equivalent of VS Code's ``URI.toString()`` for the URIs Cursor uses."""
    out = f"{scheme}:"
    if authority or scheme == "file":
        out += "//"
    if authority:
        host = authority
        if "@" in authority:
            userinfo, host = authority.split("@", 1)
            if ":" in userinfo:
                user, password = userinfo.rsplit(":", 1)
                out += quote(user, safe="") + ":" + quote(password, safe="[]:")
            else:
                out += quote(userinfo, safe="")
            out += "@"
        host = host.lower()
        if ":" in host and not host.endswith("]"):
            name, port = host.rsplit(":", 1)
            out += quote(name, safe="[]:") + ":" + port
        else:
            out += quote(host, safe="[]:")
    if path:
        m = _DRIVE_URI_PATH.match(path)
        if m:
            path = f"/{m.group(1).lower()}:{m.group(2)}"
        out += quote(path, safe="/")
    return out


def _decode_hex_json(arg: str) -> dict | None:
    if not arg or len(arg) % 2 or not re.fullmatch(r"[0-9a-fA-F]+", arg):
        return None
    try:
        data = json.loads(bytes.fromhex(arg).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _ssh_host(arg: str) -> str:
    data = _decode_hex_json(arg)
    if data:
        return str(data.get("hostName") or data.get("host") or arg)
    return arg


def _container_label(arg: str) -> str:
    data = _decode_hex_json(arg) or {}
    if data.get("containerId"):
        return f"container-{str(data['containerId'])[:12]}"
    if data.get("hostPath"):
        return str(data["hostPath"]).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return arg[:24] or "container"


def _classify(scheme: str, authority: str, path: str) -> tuple[str, str | None, str]:
    if scheme == "file":
        if authority.casefold() in ("wsl.localhost", "wsl$"):
            distro, _, rest = path.lstrip("/").partition("/")
            return WSL, distro, "/" + rest
        if authority:
            return LOCAL, None, f"//{authority}{path}"
        m = _DRIVE_URI_PATH.match(path)
        if m:
            return LOCAL, None, f"{m.group(1).lower()}:{m.group(2) or '/'}"
        return LOCAL, None, path
    if scheme == "vscode-remote":
        outer = authority.split("@", 1)[0]
        resolver, _, arg = outer.partition("+")
        resolver = resolver.lower()
        if resolver == "wsl":
            return WSL, arg, path
        if resolver == "ssh-remote":
            return SSH, _ssh_host(arg), path
        if resolver in _CONTAINER_RESOLVERS:
            return CONTAINER, _container_label(arg), path
        return REMOTE, outer, path
    return REMOTE, authority or scheme, path


@dataclass(frozen=True)
class Location:
    """A folder (or ``.code-workspace`` file) as Cursor addresses it."""

    scheme: str
    authority: str
    path: str
    kind: str
    host: str | None
    inner_path: str
    uri: str

    @classmethod
    def from_parts(cls, scheme: str, authority: str, path: str, uri: str | None = None) -> Location:
        kind, host, inner = _classify(scheme, authority, path)
        return cls(
            scheme, authority, path, kind, host, inner, uri or format_uri(scheme, authority, path)
        )

    @property
    def is_windows_path(self) -> bool:
        return self.kind == LOCAL and (
            bool(re.match(r"^[a-z]:", self.inner_path)) or self.inner_path.startswith("//")
        )

    @property
    def basename(self) -> str:
        trimmed = self.inner_path.rstrip("/")
        return trimmed.rsplit("/", 1)[-1] if trimmed else "/"

    @property
    def is_root(self) -> bool:
        return self.inner_path.rstrip("/") in ("", "/") or bool(
            re.fullmatch(r"[a-z]:/?", self.inner_path)
        )

    def fs_path(self, host_os: str) -> str:
        """VS Code's ``URI.fsPath`` as computed by a Cursor app running on ``host_os``."""
        if self.authority and len(self.path) > 1 and self.scheme == "file":
            value = f"//{self.authority}{self.path}"
        else:
            m = _DRIVE_URI_PATH.match(self.path)
            value = f"{m.group(1).lower()}:{m.group(2)}" if m else self.path
        return value.replace("/", "\\") if host_os == WINDOWS else value

    def uri_obj(self, host_os: str) -> dict:
        """The serialized URI object Cursor stores inside chat metadata."""
        obj: dict = {"$mid": 1, "fsPath": self.fs_path(host_os)}
        if host_os == WINDOWS:
            obj["_sep"] = 1
        obj["external"] = self.uri
        obj["path"] = self.path
        obj["scheme"] = self.scheme
        if self.authority:
            obj["authority"] = self.authority
        return obj

    def child(self, tail: str) -> Location:
        if not tail.strip("/"):
            return self
        return Location.from_parts(
            self.scheme, self.authority, self.path.rstrip("/") + "/" + tail.lstrip("/")
        )

    def place_key(self) -> tuple[str, str, str]:
        inner = self.inner_path.rstrip("/") or "/"
        if self.is_windows_path:
            inner = inner.casefold()
        return (self.kind, (self.host or "").casefold(), inner)

    def same_place(self, other: Location | None) -> bool:
        return other is not None and self.place_key() == other.place_key()

    def label(self) -> str:
        if self.kind == LOCAL:
            return self.inner_path
        return f"{self.kind}:{self.host} {self.inner_path}"


def parse_uri(uri: str | None) -> Location | None:
    if not uri or ":" not in uri:
        return None
    parts = urlsplit(uri)
    if not parts.scheme:
        return None
    return Location.from_parts(
        parts.scheme.lower(), unquote(parts.netloc), unquote(parts.path), uri=uri
    )


def parse_uri_obj(obj: object) -> Location | None:
    if isinstance(obj, str):
        return parse_uri(obj)
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("external"), str):
        return parse_uri(obj["external"])
    if isinstance(obj.get("scheme"), str) and isinstance(obj.get("path"), str):
        return Location.from_parts(obj["scheme"], obj.get("authority") or "", obj["path"])
    return None


def local_location(native_path: str, host_os: str) -> Location:
    """A ``file://`` location for a folder on the machine running Cursor."""
    p = native_path
    if host_os == WINDOWS:
        p = p.replace("\\", "/")
        if p.startswith("//"):
            host, _, rest = p[2:].partition("/")
            return Location.from_parts("file", host, "/" + rest)
        if re.match(r"^[A-Za-z]:", p):
            p = "/" + p
    return Location.from_parts("file", "", p)


def wsl_location(distro: str, posix_path: str) -> Location:
    return Location.from_parts("vscode-remote", f"wsl+{distro.lower()}", posix_path)
