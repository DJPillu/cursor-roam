"""Push and pull user-level config files.

Each machine publishes ``machines/<machine>/config.json``: synced path -> object id and
modification time (or a deletion marker). On pull, the newest version of every path from
the other machines is applied when the local copy has not changed since the last sync;
when both sides changed, the incoming version is written next to the local file as
``<name>.roam-conflict-<machine>`` instead of overwriting it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from ..console import info, table, warn
from ..datastore import sha256
from ..errors import RoamError
from ..hosts.platform import cursor_cli
from .manifest import ALWAYS_EXCLUDE, Root, collect, config_roots, patterns_for, target_path
from .overlays import Overlay, apply_overlay, get_dotted, set_dotted, strip_overlay
from .secrets import restore, scrub_mcp

HOME_VAR = "${userHome}"


def _dump(data: Any) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _home_pattern(home: Path) -> re.Pattern[str]:
    text = str(home)
    variants = {re.escape(text), re.escape(text.replace("\\", "/"))}
    flags = re.IGNORECASE if re.match(r"^[A-Za-z]:", text) else 0
    return re.compile(
        "(" + "|".join(sorted(variants, key=len, reverse=True)) + r")(?=[\\/]|$)", flags
    )


def _replace_home(data: Any, pattern: re.Pattern[str]) -> Any:
    if isinstance(data, str):
        return pattern.sub(lambda _: HOME_VAR, data)
    if isinstance(data, list):
        return [_replace_home(v, pattern) for v in data]
    if isinstance(data, dict):
        return {k: _replace_home(v, pattern) for k, v in data.items()}
    return data


class ConfigSync:
    def __init__(self, ctx):
        self.ctx = ctx
        self.store = ctx.store
        self.state = ctx.state
        self.secrets = ctx.secrets
        self.settings = ctx.config.config_sync
        self.roots = config_roots(ctx)
        self.excludes = ALWAYS_EXCLUDE + tuple(self.settings.exclude)

    # local side -----------------------------------------------------------------

    def _local(self) -> dict[str, list[tuple[Root, Path]]]:
        files: dict[str, list[tuple[Root, Path]]] = {}
        for root in self.roots:
            patterns = patterns_for(root.namespace, self.settings.extra_paths)
            for rel, path in collect(root, patterns, self.excludes).items():
                files.setdefault(rel, []).append((root, path))
        return files

    def _overlay(self, os_name: str, relpath: str) -> Overlay | None:
        path = self.store.overlay_path(os_name, relpath)
        try:
            return Overlay.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def _previous_shared(self, relpath: str) -> Any:
        entry = self.store.config_manifest(self.ctx.machine).get("files", {}).get(relpath)
        if not entry or entry.get("deleted"):
            return None
        try:
            return json.loads(self.store.get(entry["o"]))
        except (OSError, ValueError, KeyError):
            return None

    def canonical(self, relpath: str, root: Root, raw: bytes, record: bool) -> bytes:
        """The machine-independent form of a local file, as stored in the sync data."""
        if not relpath.endswith(".json"):
            return raw
        is_mcp = relpath.endswith("/mcp.json")
        overlay = self._overlay(root.os_name, relpath)
        if not is_mcp and overlay is None:
            return raw
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return raw
        if overlay is not None:
            data = strip_overlay(data, overlay, self._previous_shared(relpath))
        if is_mcp:
            data, found = scrub_mcp(data)
            if record and found:
                self.secrets.values.update(found)
            data = _replace_home(data, _home_pattern(root.path))
        return _dump(data)

    def materialize(self, relpath: str, root: Root, stored: bytes) -> tuple[bytes, list[str]]:
        """What to write locally for a stored version (overlay merged, secrets filled in)."""
        if not relpath.endswith(".json"):
            return stored, []
        is_mcp = relpath.endswith("/mcp.json")
        overlay = self._overlay(root.os_name, relpath)
        if not is_mcp and overlay is None:
            return stored, []
        try:
            data = json.loads(stored.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return stored, []
        if overlay is not None:
            data = apply_overlay(data, overlay)
        missing: list[str] = []
        if is_mcp:
            data, missing = restore(data, self.secrets.values)
        return _dump(data), missing

    def _local_state(self, files) -> dict[str, tuple[str, int, Root, Path]]:
        """Newest local copy of each path: (canonical sha, mtime ms, root, path)."""
        result = {}
        for rel, copies in files.items():
            best = None
            for root, path in copies:
                try:
                    mtime = int(path.stat().st_mtime * 1000)
                except OSError:
                    continue
                if best is None or mtime > best[0]:
                    best = (mtime, root, path)
            if best is None:
                continue
            mtime, root, path = best
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            result[rel] = (sha256(self.canonical(rel, root, raw, record=False)), mtime, root, path)
        return result

    # push -----------------------------------------------------------------------

    def push(self, dry_run: bool = False, quiet: bool = False) -> list[str]:
        machine = self.ctx.machine
        previous = self.store.config_manifest(machine).get("files", {})
        baseline = self.state.config_baseline
        files = self._local()
        manifest: dict[str, dict] = {}
        changed = []
        now = int(time.time() * 1000)
        for rel, copies in sorted(files.items()):
            best = max(copies, key=lambda c: c[1].stat().st_mtime)
            root, path = best
            raw = path.read_bytes()
            stored = self.canonical(rel, root, raw, record=not dry_run)
            sha = sha256(stored)
            mtime = int(path.stat().st_mtime * 1000)
            old = previous.get(rel)
            if old and old.get("o") == sha:
                manifest[rel] = old
                continue
            changed.append(rel)
            if not dry_run:
                self.store.put(stored, sha=sha)
            manifest[rel] = {"o": sha, "mtime": mtime, "size": len(stored)}
        for rel, old in previous.items():
            if rel in manifest:
                continue
            if old.get("deleted"):
                manifest[rel] = old
            elif rel in baseline:
                changed.append(rel)
                manifest[rel] = {"deleted": True, "mtime": now}
        extensions = self._extensions() if self.settings.include_extensions else None
        if not dry_run:
            payload: dict[str, Any] = {"files": manifest, "updated": now}
            if extensions is not None:
                payload["extensions"] = extensions
            self.store.write_config_manifest(machine, payload)
            for rel, entry in manifest.items():
                if entry.get("deleted"):
                    baseline.pop(rel, None)
                else:
                    baseline[rel] = entry["o"]
            self.secrets.save()
            self.ctx.save_state()
        if changed and not quiet:
            info(f"config: {'would push' if dry_run else 'pushed'} {len(changed)} file(s)")
            for rel in changed[:20]:
                info(f"  {rel}")
        elif not quiet:
            info("config: nothing new to push")
        return changed

    # pull -----------------------------------------------------------------------

    def _remote(self) -> dict[str, tuple[str, dict]]:
        newest: dict[str, tuple[str, dict]] = {}
        for machine in self.store.machines():
            if machine == self.ctx.machine:
                continue
            for rel, entry in self.store.config_manifest(machine).get("files", {}).items():
                current = newest.get(rel)
                if current is None or entry.get("mtime", 0) > current[1].get("mtime", 0):
                    newest[rel] = (machine, entry)
        return newest

    def _write(self, rel: str, stored: bytes, suffix: str = "") -> list[str]:
        missing_all: list[str] = []
        for root in self.roots:
            if root.namespace != rel.split("/", 1)[0]:
                continue
            data, missing = self.materialize(rel, root, stored)
            missing_all += missing
            path = target_path(root, rel)
            if suffix:
                path = path.with_name(path.name + suffix)
            try:
                if path.is_file() and path.read_bytes() == data:
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".roam-tmp")
                tmp.write_bytes(data)
                os.replace(tmp, path)
            except OSError as exc:
                warn(f"could not write {path}: {exc}")
        return missing_all

    def _delete(self, rel: str) -> None:
        for root in self.roots:
            if root.namespace == rel.split("/", 1)[0]:
                try:
                    target_path(root, rel).unlink(missing_ok=True)
                except OSError as exc:
                    warn(f"could not delete {target_path(root, rel)}: {exc}")

    def pull(self, dry_run: bool = False, quiet: bool = False) -> list[str]:
        baseline = self.state.config_baseline
        local = self._local_state(self._local())
        applied, conflicts, missing = [], [], set()
        for rel, (machine, entry) in sorted(self._remote().items()):
            base = baseline.get(rel)
            mine = local.get(rel)
            local_sha = mine[0] if mine else None
            if entry.get("deleted"):
                if mine and local_sha == base:
                    applied.append(f"delete {rel}")
                    if not dry_run:
                        self._delete(rel)
                        baseline.pop(rel, None)
                continue
            remote_sha = entry["o"]
            if remote_sha == local_sha:
                baseline[rel] = remote_sha
                if rel.endswith(".json") and not dry_run and self.store.has(remote_sha):
                    missing.update(self._write(rel, self.store.get(remote_sha)))
                continue
            if not self.store.has(remote_sha):
                continue
            if mine is None or local_sha == base:
                applied.append(rel)
                if not dry_run:
                    missing.update(self._write(rel, self.store.get(remote_sha)))
                    baseline[rel] = remote_sha
            elif remote_sha == base:
                continue
            else:
                conflicts.append((rel, machine))
                if not dry_run:
                    self._write(rel, self.store.get(remote_sha), f".roam-conflict-{machine}")
        if self.settings.include_extensions and not dry_run:
            self._install_missing_extensions()
        if not dry_run:
            self.ctx.save_state()
        if not quiet or applied or conflicts:
            verb = "would apply" if dry_run else "applied"
            info(
                f"config: {verb} {len(applied)} change(s)"
                + (f", {len(conflicts)} conflict(s)" if conflicts else "")
            )
            for rel in applied[:20]:
                info(f"  {rel}")
        for rel, machine in conflicts:
            warn(
                f"{rel} changed here and on {machine}; "
                f"their version is saved as *.roam-conflict-{machine}"
            )
        if missing:
            warn(
                "mcp.json needs secrets that are not set on this machine: "
                + ", ".join(sorted(missing))
                + ". Set them with `cursor-roam config secret set <name>`, "
                "then run `cursor-roam config pull`."
            )
        return applied

    # status / helpers ----------------------------------------------------------

    def status(self) -> int:
        baseline = self.state.config_baseline
        local = self._local_state(self._local())
        remote = self._remote()
        rows = []
        for rel in sorted(set(local) | set(remote)):
            mine = local.get(rel)
            theirs = remote.get(rel)
            base = baseline.get(rel)
            local_sha = mine[0] if mine else None
            remote_sha = None if not theirs or theirs[1].get("deleted") else theirs[1].get("o")
            if theirs and theirs[1].get("deleted"):
                state = "deleted elsewhere"
            elif local_sha and local_sha == remote_sha:
                state = "in sync"
            elif mine and not theirs:
                state = "local only (push)" if local_sha != base else "in sync"
            elif theirs and not mine:
                state = "incoming"
            elif remote_sha == base:
                state = "changed here (push)"
            elif local_sha == base:
                state = "incoming"
            else:
                state = "CONFLICT"
            rows.append([rel, state, theirs[0] if theirs else "-"])
        if rows:
            table(rows, ["path", "state", "from"])
        else:
            info("No synced config files found.")
        return 0

    def os_only(self, relpath: str, dotted: str) -> None:
        if not relpath.endswith(".json"):
            raise RoamError("Only keys inside JSON files can be made OS-specific.")
        files = self._local()
        if relpath not in files:
            raise RoamError(f"{relpath} does not exist locally. See `cursor-roam config status`.")
        root, path = files[relpath][0]
        data = json.loads(path.read_text(encoding="utf-8"))
        try:
            value = get_dotted(data, dotted)
        except KeyError:
            raise RoamError(f"{dotted} not found in {path}") from None
        overlay_path: Path = self.store.overlay_path(root.os_name, relpath)
        overlay = self._overlay(root.os_name, relpath) or Overlay()
        set_dotted(overlay.values, dotted, value)
        if dotted not in overlay.owned:
            overlay.owned.append(dotted)
        overlay_path.parent.mkdir(parents=True, exist_ok=True)
        overlay_path.write_bytes(_dump(overlay.to_json()))
        info(
            f"{dotted} in {relpath} now only applies to {root.os_name}. "
            "Run `cursor-roam config push`."
        )

    def _extensions(self) -> list[str] | None:
        cli = cursor_cli()
        if not cli:
            return None
        try:
            out = subprocess.run(
                [cli, "--list-extensions"], capture_output=True, text=True, timeout=60
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if out.returncode != 0:
            return None
        return sorted({line.strip() for line in out.stdout.splitlines() if line.strip()})

    def _install_missing_extensions(self) -> None:
        mine = set(self._extensions() or [])
        cli = cursor_cli()
        if not cli:
            return
        wanted: set[str] = set()
        for machine in self.store.machines():
            if machine != self.ctx.machine:
                wanted.update(self.store.config_manifest(machine).get("extensions") or [])
        for ext in sorted(wanted - mine):
            info(f"installing extension {ext}")
            subprocess.run([cli, "--install-extension", ext], capture_output=True, timeout=300)
