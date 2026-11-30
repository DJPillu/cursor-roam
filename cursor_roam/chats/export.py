"""Export chats from a Cursor install into the data store (``push``)."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import __version__
from ..console import Progress
from ..datastore import DataStore
from ..identity.project import GLOBAL_PROJECT, Project, ProjectResolver
from ..store.install import CursorInstall, project_dir_name
from ..store.sqlite_io import count_prefix, get, scan_prefix
from .discover import ChatRef
from .protobuf_refs import agent_blob_closure, decode_conversation_state, hash_candidates

MANIFEST_FORMAT = 1

# cursorDiskKV prefixes keyed by ``<prefix>:<composerId>:...`` that belong to one chat.
CHAT_PREFIXES = (
    "bubbleId",
    "checkpointId",
    "composerConvHeaders",
    "messageRequestContext",
    "ofsContent",
    "codeBlockDiff",
    "codeBlockPartialInlineDiffFates",
)
_CONTENT_REF = re.compile(rb"composer\.content\.([0-9a-f]{64})")
_DAY_MS = 86_400_000


def fingerprint(conn, header, agent_state: bool) -> str:
    bubbles = count_prefix(conn, "cursorDiskKV", f"bubbleId:{header.composer_id}:")
    checkpoint = header.value.get("conversationCheckpointLastUpdatedAt")
    return "|".join(
        str(x)
        for x in (
            header.last_updated_at,
            checkpoint,
            bubbles,
            header.name,
            int(header.is_archived),
            int(agent_state),
        )
    )


def wants_agent_state(header, days: int, previously: bool, now_ms: int | None = None) -> bool:
    if previously or days < 0:
        return True
    if days == 0:
        return False
    now_ms = now_ms or int(time.time() * 1000)
    return header.updated >= now_ms - days * _DAY_MS


class Exporter:
    def __init__(
        self,
        install: CursorInstall,
        store: DataStore,
        resolver: ProjectResolver,
        machine: str,
    ):
        self.install = install
        self.store = store
        self.resolver = resolver
        self.machine = machine
        self._glass: tuple[dict[str, dict], dict[str, str]] | None = None

    def project_for(self, ref: ChatRef) -> Project:
        return GLOBAL_PROJECT if ref.is_global else self.resolver.resolve(ref.location)

    def _glass_project(self, composer_id: str) -> dict | None:
        if self._glass is None:
            projects = {p.get("id"): p for p in self.install.glass_projects()}
            self._glass = (projects, self.install.glass_membership())
        projects, membership = self._glass
        project = projects.get(membership.get(composer_id))
        if not project:
            return None
        uri = (project.get("workspace") or {}).get("uri") or {}
        return {"name": project.get("name"), "workspaceUri": uri.get("external")}

    def _entries(self, conn, composer_id: str) -> list[tuple[str, tuple[str, bytes]]]:
        entries = []
        main = get(conn, "cursorDiskKV", f"composerData:{composer_id}")
        if main is not None:
            entries.append((f"composerData:{composer_id}", main))
        for prefix in CHAT_PREFIXES:
            exact = get(conn, "cursorDiskKV", f"{prefix}:{composer_id}")
            if exact is not None:
                entries.append((f"{prefix}:{composer_id}", exact))
            entries.extend(scan_prefix(conn, "cursorDiskKV", f"{prefix}:{composer_id}:"))
        return entries

    def _transcripts(self, ref: ChatRef) -> dict[str, str]:
        name = project_dir_name(ref.location, ref.header.workspace_id, self.install.host_os)
        for root in self.install.transcript_roots(ref.location):
            directory = root / name / "agent-transcripts" / ref.composer_id
            try:
                if not directory.is_dir():
                    continue
                files = {}
                for path in sorted(directory.rglob("*")):
                    if path.is_file() and path.stat().st_size < 50_000_000:
                        rel = path.relative_to(directory).as_posix()
                        files[rel] = self.store.put(path.read_bytes())
                return files
            except OSError:
                continue
        return {}

    def export(self, ref: ChatRef, project: Project, agent_state: bool, fp: str) -> dict:
        conn = self.install.connect()
        header = ref.header
        cid = header.composer_id
        conn.execute("BEGIN")
        try:
            raw_entries = self._entries(conn, cid)
            entries: dict[str, dict] = {}
            bubble_ids: list[str] = []
            content_hashes: set[str] = set()
            conversation_state = None
            composer_v = None
            for key, (typ, data) in raw_entries:
                entries[key] = {"t": typ, "o": self.store.put(data), "n": len(data)}
                if key.startswith("bubbleId:"):
                    bubble_ids.append(key.split(":", 2)[2])
                if typ == "text":
                    content_hashes.update(m.decode() for m in _CONTENT_REF.findall(data))
                if key == f"composerData:{cid}":
                    try:
                        parsed = json.loads(data)
                        conversation_state = parsed.get("conversationState")
                        composer_v = parsed.get("_v")
                    except (ValueError, AttributeError):
                        pass
            content = {}
            for h in sorted(content_hashes):
                value = get(conn, "cursorDiskKV", f"composer.content.{h}")
                if value is not None:
                    content[h] = {"t": value[0], "o": self.store.put(value[1])}
            blobs: list[str] = []
            if agent_state:
                state = decode_conversation_state(conversation_state)
                if state:
                    blobs = agent_blob_closure(
                        conn,
                        hash_candidates(state),
                        on_blob=lambda h, data: self.store.put(data, sha=h),
                    )
        finally:
            conn.execute("COMMIT")
        location = ref.location
        return {
            "format": MANIFEST_FORMAT,
            "composerId": cid,
            "name": header.name,
            "fingerprint": fp,
            "exportedAt": int(time.time() * 1000),
            "tool": f"cursor-roam {__version__}",
            "project": {
                "key": project.key,
                "resolved": project.resolved,
                "source": project.source,
                "basename": project.basename,
            },
            "global": ref.is_global,
            "workspace": None
            if location is None
            else {
                "uri": location.uri,
                "kind": location.kind,
                "host": location.host,
                "path": location.inner_path,
            },
            "source": {
                "machine": self.machine,
                "os": self.install.host_os,
                "home": str(Path.home()),
                "cursorVersion": self.install.cursor_version,
                "schema": self.install.schema.fingerprint,
                "composerVersion": composer_v,
            },
            "header": header.to_json(),
            "glassProject": self._glass_project(cid),
            "bubbleIds": sorted(bubble_ids),
            "entries": dict(sorted(entries.items())),
            "content": content,
            "agentState": {"included": agent_state, "blobs": sorted(blobs)},
            "transcript": self._transcripts(ref),
        }


@dataclass
class PushReport:
    exported: list[str] = field(default_factory=list)
    unchanged: int = 0
    skipped_imported: int = 0
    objects: int = 0
    bytes: int = 0


class Pusher:
    def __init__(self, ctx):
        self.ctx = ctx
        self.install: CursorInstall = ctx.install
        self.store: DataStore = ctx.store
        self.exporter = Exporter(ctx.install, ctx.store, ctx.resolver, ctx.machine)

    def run(
        self,
        refs: list[ChatRef],
        agent_state_days: int,
        dry_run: bool = False,
    ) -> PushReport:
        machine = self.ctx.machine
        conn = self.install.connect()
        index = self.store.chat_index(machine)
        imported = self.ctx.state.imported
        report = PushReport()
        progress = Progress("exporting", len(refs))
        now_ms = int(time.time() * 1000)
        for n, ref in enumerate(refs, 1):
            cid = ref.composer_id
            progress.update(n, ref.header.name)
            previous = index.get(cid, {})
            agent = wants_agent_state(
                ref.header, agent_state_days, bool(previous.get("agentState")), now_ms
            )
            fp = fingerprint(conn, ref.header, agent)
            if previous.get("fingerprint") == fp:
                report.unchanged += 1
                continue
            if imported.get(cid, {}).get("localFingerprint") == fp and not previous:
                report.skipped_imported += 1
                continue
            project = self.exporter.project_for(ref)
            report.exported.append(cid)
            if dry_run:
                continue
            manifest = self.exporter.export(ref, project, agent, fp)
            old_slug = previous.get("slug")
            if old_slug and old_slug != project.slug:
                self.store.manifest_path(machine, old_slug, cid).unlink(missing_ok=True)
            self.store.write_manifest(machine, project.slug, manifest)
            index[cid] = {
                "slug": project.slug,
                "project": project.key,
                "name": manifest["name"],
                "lastUpdatedAt": ref.header.updated,
                "bubbles": len(manifest["bubbleIds"]),
                "fingerprint": fp,
                "agentState": agent,
                "global": ref.is_global,
            }
        progress.done()
        if not dry_run:
            self.store.write_chat_index(machine, index)
            self.store.write_machine_info(
                machine,
                {
                    "machine": machine,
                    "installId": self.ctx.config.install_id,
                    "os": self.install.host_os,
                    "cursorVersion": self.install.cursor_version,
                    "schema": self.install.schema.to_json(),
                    "tool": f"cursor-roam {__version__}",
                    "lastPush": now_ms,
                    "chats": len(index),
                },
            )
        report.objects = self.store.objects_written
        report.bytes = self.store.bytes_written
        return report
