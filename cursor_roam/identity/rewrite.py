"""Rewrite workspace paths and URIs inside chat data when it moves between machines.

A chat started in ``vscode-remote://wsl+ubuntu/home/me/app`` on Windows and opened on a Mac
at ``/Users/me/app`` needs every reference to the old root rewritten: serialized URI
objects (scheme, authority, path, fsPath, external), URI strings, Windows/posix file paths
and ``ofsContent:<chat>:<uri>`` keys. Encrypted agent state is never touched.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..hosts.platform import WINDOWS
from .workspace_uri import Location

SKIP_KEYS = frozenset(
    {"conversationState", "blobEncryptionKey", "speculativeSummarizationEncryptionKey"}
)
_TAIL = r"(?:[\\/][^\s\"'`<>|*?\x00-\x1f]*)?"
_BOUNDARY = r"(?=[\\/]|$|[^A-Za-z0-9._%~-])"


@dataclass(frozen=True)
class Mapping:
    src: Location
    dst: Location


def _source_forms(loc: Location, host_os: str) -> list[tuple[str, str, bool]]:
    """Spellings of ``loc`` in data written on ``host_os``: (form, literal, case_insensitive)."""
    win = loc.is_windows_path
    remote_ci = bool(loc.authority)
    forms: list[tuple[str, str, bool]] = [("uri", loc.uri, win or remote_ci)]
    decoded = f"{loc.scheme}://{loc.authority}{loc.path}"
    forms.append(("uri", decoded, win or remote_ci))
    forms.append(("fs", loc.fs_path(host_os), win))
    if win:
        forms.append(("fwd", loc.fs_path(host_os).replace("\\", "/"), True))
        forms.append(("upath", loc.path, True))
    else:
        forms.append(("upath", loc.path, False))
    unique: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for form, literal, ci in forms:
        marker = literal.casefold() if ci else literal
        if literal and marker not in seen:
            seen.add(marker)
            unique.append((form, literal, ci))
    return unique


def _dest_form(dst: Location, form: str, dst_os: str) -> str:
    if form == "uri":
        return dst.uri
    if form == "fs":
        return dst.fs_path(dst_os)
    if form == "fwd":
        return dst.fs_path(dst_os).replace("\\", "/")
    return dst.path


def _convert_tail(tail: str, form: str, dst_os: str) -> str:
    if not tail or form == "uri":
        return tail
    if form == "fs" and dst_os == WINDOWS:
        return tail.replace("/", "\\")
    return tail.replace("\\", "/")


class PathMapper:
    def __init__(self, mappings: list[Mapping], src_os: str, dst_os: str):
        self.src_os = src_os
        self.dst_os = dst_os
        self.mappings = [
            m
            for m in mappings
            if not m.src.is_root and not (m.src.uri == m.dst.uri and src_os == dst_os)
        ]
        alts = []
        for index, mapping in enumerate(self.mappings):
            for form, literal, ci in _source_forms(mapping.src, src_os):
                alts.append((len(literal), index, form, literal, ci))
        alts.sort(key=lambda a: -a[0])
        self._forms: list[tuple[int, str]] = []
        pieces = []
        for n, (_, index, form, literal, ci) in enumerate(alts):
            body = re.escape(literal)
            if ci:
                body = f"(?i:{body})"
            pieces.append(f"(?P<r{n}>{body}){_BOUNDARY}(?P<t{n}>{_TAIL})")
            self._forms.append((index, form))
        self._regex = re.compile("|".join(pieces)) if pieces else None
        anchors = {re.escape(m.src.basename) for m in self.mappings if m.src.basename}
        self._anchor = re.compile("|".join(sorted(anchors)), re.IGNORECASE) if anchors else None

    @property
    def identity(self) -> bool:
        return self._regex is None

    def _sub(self, match: re.Match[str]) -> str:
        n = int(match.lastgroup[1:])
        index, form = self._forms[n]
        dst = self.mappings[index].dst
        return _dest_form(dst, form, self.dst_os) + _convert_tail(
            match.group(f"t{n}"), form, self.dst_os
        )

    def rewrite_str(self, text: str) -> str:
        if self._regex is None or self._anchor is None or not self._anchor.search(text):
            return text
        return self._regex.sub(self._sub, text)

    def _rewrite_uri_obj(self, obj: dict) -> dict | None:
        scheme = obj.get("scheme")
        path = obj.get("path")
        authority = obj.get("authority") or ""
        for mapping in self.mappings:
            src = mapping.src
            if scheme != src.scheme or authority.casefold() != src.authority.casefold():
                continue
            root = src.path.rstrip("/")
            candidate, prefix = (
                (path.casefold(), root.casefold()) if src.is_windows_path else (path, root)
            )
            if candidate != prefix and not candidate.startswith(prefix + "/"):
                continue
            loc = mapping.dst.child(path[len(root) :])
            new = dict(obj)
            new["scheme"] = loc.scheme
            new["path"] = loc.path
            if loc.authority:
                new["authority"] = loc.authority
            else:
                new.pop("authority", None)
            if "fsPath" in obj:
                new["fsPath"] = loc.fs_path(self.dst_os)
                if self.dst_os == WINDOWS:
                    new["_sep"] = 1
                else:
                    new.pop("_sep", None)
            if "external" in obj:
                new["external"] = loc.uri
            return new
        return None

    def rewrite(self, value: Any) -> Any:
        if self._regex is None:
            return value
        if isinstance(value, str):
            return self.rewrite_str(value)
        if isinstance(value, list):
            return [self.rewrite(v) for v in value]
        if isinstance(value, dict):
            if isinstance(value.get("scheme"), str) and isinstance(value.get("path"), str):
                new = self._rewrite_uri_obj(value)
                if new is not None:
                    return new
            return {k: (v if k in SKIP_KEYS else self.rewrite(v)) for k, v in value.items()}
        return value


def dump_json(value: Any) -> bytes:
    """Serialize like ``JSON.stringify`` (compact, non-ASCII kept)."""
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(value, separators=(",", ":")).encode("ascii")


def transform_text_value(
    data: bytes,
    mapper: PathMapper | None,
    replacements: dict[str, str],
    edit=None,
) -> bytes:
    """Apply id replacements, path rewriting and an optional JSON edit to a stored value."""
    if not replacements and (mapper is None or mapper.identity) and edit is None:
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    for old, new in replacements.items():
        text = text.replace(old, new)
    try:
        value = json.loads(text)
    except ValueError:
        return (mapper.rewrite_str(text) if mapper else text).encode("utf-8")
    if mapper is not None:
        value = mapper.rewrite(value)
    if edit is not None:
        value = edit(value)
    return dump_json(value)
