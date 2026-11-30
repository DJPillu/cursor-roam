"""Per-OS overlays for synced JSON files.

``overlays/<os>/<path>`` in the sync data looks like::

    {"owned": ["mcpServers.my-windows-tool"],
     "values": {"mcpServers": {"my-windows-tool": {"command": "C:\\\\tools\\\\x.exe"}}}}

``values`` is deep-merged over the shared file when it is written on that OS. The dotted
keys in ``owned`` belong to the overlay: local edits to them never reach the shared
version, so an OS-specific MCP server or path stays on machines running that OS.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

_MISSING = object()


@dataclass
class Overlay:
    owned: list[str] = field(default_factory=list)
    values: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: Any) -> Overlay | None:
        if not isinstance(data, dict):
            return None
        owned = [k for k in data.get("owned", []) if isinstance(k, str)]
        values = data.get("values") if isinstance(data.get("values"), dict) else {}
        return cls(owned, values)

    def to_json(self) -> dict:
        return {"owned": sorted(set(self.owned)), "values": self.values}


def deep_merge(base: Any, overlay: Any) -> Any:
    if not isinstance(base, dict) or not isinstance(overlay, dict):
        return copy.deepcopy(overlay)
    merged = copy.deepcopy(base)
    for key, value in overlay.items():
        if value is None:
            merged.pop(key, None)
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def get_dotted(data: Any, dotted: str, default: Any = _MISSING) -> Any:
    current = data
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            if default is _MISSING:
                raise KeyError(dotted)
            return default
        current = current[part]
    return current


def set_dotted(data: dict, dotted: str, value: Any) -> dict:
    parts = dotted.split(".")
    current = data
    for part in parts[:-1]:
        nxt = current.get(part)
        if not isinstance(nxt, dict):
            nxt = current[part] = {}
        current = nxt
    current[parts[-1]] = value
    return data


def del_dotted(data: Any, dotted: str) -> None:
    parts = dotted.split(".")
    current = data
    for part in parts[:-1]:
        if not isinstance(current, dict) or part not in current:
            return
        current = current[part]
    if isinstance(current, dict):
        current.pop(parts[-1], None)


def apply_overlay(data: Any, overlay: Overlay) -> Any:
    return deep_merge(data, overlay.values)


def strip_overlay(local: Any, overlay: Overlay, previous_shared: Any) -> Any:
    """``local`` with every overlay-owned key reset to the previous shared value (or removed)."""
    if not isinstance(local, dict):
        return copy.deepcopy(local)
    result = copy.deepcopy(local)
    for dotted in overlay.owned:
        try:
            previous = get_dotted(previous_shared, dotted)
        except KeyError:
            del_dotted(result, dotted)
        else:
            set_dotted(result, dotted, copy.deepcopy(previous))
    return result
