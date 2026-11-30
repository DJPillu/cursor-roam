"""Keep secrets in ``mcp.json`` out of the sync data.

Values that look secret are replaced with ``${secret:<server>.<field>.<name>}`` before the
file is stored, and filled back in from ``~/.cursor-roam/secrets.json`` when it is written
on a machine. A machine that lacks a secret keeps the placeholder and gets a warning.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

PLACEHOLDER = re.compile(r"\$\{secret:([^}]+)\}")
_SECRET_NAME = re.compile(
    r"(token|secret|passw|api[-_]?key|apikey|auth|credential|private[-_]?key|access[-_]?key|cookie|session|^pat$|_pat$)",
    re.IGNORECASE,
)
_TOKENISH = re.compile(r"^(bearer\s+|basic\s+)?[A-Za-z0-9_\-./+=:]{20,}$", re.IGNORECASE)


def _looks_secret(name: str, value: str) -> bool:
    if not value or "${" in value:
        return False
    if _SECRET_NAME.search(name):
        return True
    token = _TOKENISH.match(value)
    return (
        bool(token)
        and any(c.isdigit() for c in value)
        and any(c.isalpha() for c in value)
        and "/" not in value[:2]
    )


def _placeholder(name: str) -> str:
    return "${secret:" + name + "}"


def scrub_mcp(data: Any) -> tuple[Any, dict[str, str]]:
    found: dict[str, str] = {}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return data, found
    for server_name, server in servers.items():
        if not isinstance(server, dict):
            continue
        for field in ("env", "headers"):
            values = server.get(field)
            if not isinstance(values, dict):
                continue
            for key, value in list(values.items()):
                if isinstance(value, str) and _looks_secret(key, value):
                    name = f"{server_name}.{field}.{key}"
                    found[name] = value
                    values[key] = _placeholder(name)
        args = server.get("args")
        if isinstance(args, list):
            previous = ""
            for i, arg in enumerate(args):
                if not isinstance(arg, str):
                    previous = ""
                    continue
                flag, sep, value = arg.partition("=")
                if (
                    sep
                    and flag.startswith("-")
                    and _SECRET_NAME.search(flag)
                    and value
                    and "${" not in value
                ):
                    name = f"{server_name}.args.{flag.lstrip('-')}"
                    found[name] = value
                    args[i] = f"{flag}={_placeholder(name)}"
                elif previous.startswith("-") and _SECRET_NAME.search(previous) and "${" not in arg:
                    name = f"{server_name}.args.{previous.lstrip('-')}"
                    found[name] = arg
                    args[i] = _placeholder(name)
                previous = arg
        url = server.get("url")
        if isinstance(url, str) and "?" in url:
            parts = urlsplit(url)
            query = []
            changed = False
            for key, value in parse_qsl(parts.query, keep_blank_values=True):
                if _SECRET_NAME.search(key) and value and "${" not in value:
                    name = f"{server_name}.url.{key}"
                    found[name] = value
                    query.append((key, _placeholder(name)))
                    changed = True
                else:
                    query.append((key, value))
            if changed:
                server["url"] = urlunsplit(parts._replace(query=urlencode(query, safe="${}:")))
    return data, found


def restore(data: Any, secrets: dict[str, str]) -> tuple[Any, list[str]]:
    """Fill placeholders back in; returns the data and the names that are not known here."""
    missing: list[str] = []

    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in secrets:
            return secrets[name]
        missing.append(name)
        return match.group(0)

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return PLACEHOLDER.sub(sub, value)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value

    return walk(data), missing
