"""Import chats from the data store into a Cursor install (``pull``)."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from ..console import Progress, warn
from ..errors import RoamError
from ..hosts.process import processes_using
from ..identity.rewrite import Mapping, PathMapper, dump_json, transform_text_value
from ..identity.workspace_ids import workspace_storage_id
from ..identity.workspace_uri import (
    CONTAINER,
    LOCAL,
    REMOTE,
    SSH,
    WSL,
    Location,
    local_location,
    parse_uri,
    parse_uri_obj,
)
from ..store.adapters import ChatIndex, Header
from ..store.install import is_global_workspace_id, project_dir_name
from ..store.journal import UndoJournal
from ..store.schema import KNOWN_MAX_COMPOSER_VERSION
from ..store.sqlite_io import DatabaseBusy, exists, get_json, init_kv_db, keys_with_prefix
from ..store.writer import DbWriter
from .export import fingerprint, wants_agent_state

NEW, UPDATE, COPY, REINDEX, SKIP = "new", "update", "copy", "reindex", "skip"
_KIND_RANK = {LOCAL: 0, WSL: 0, CONTAINER: 1, SSH: 2, REMOTE: 3}


@dataclass
class Candidate:
    machine: str
    composer_id: str
    summary: dict

    @property
    def slug(self) -> str:
        return self.summary["slug"]

    @property
    def fingerprint(self) -> str | None:
        return self.summary.get("fingerprint")

    @property
    def rank(self) -> tuple[int, int]:
        return (self.summary.get("lastUpdatedAt") or 0, self.summary.get("bubbles") or 0)


@dataclass
class Target:
    workspace_id: str
    location: Location | None
    create: bool = False


@dataclass
class Plan:
    candidate: Candidate
    manifest: dict
    action: str
    reason: str = ""
    target: Target | None = None
    new_id: str | None = None
    header: Header | None = None

    @property
    def name(self) -> str:
        return self.manifest.get("name") or "(untitled)"

    @property
    def project_key(self) -> str:
        return self.manifest.get("project", {}).get("key", "?")


@dataclass
class PullReport:
    applied: list[Plan] = field(default_factory=list)
    errors: list[tuple[Plan, str]] = field(default_factory=list)
    journal: Path | None = None


def _is_md5(value: str | None) -> bool:
    return bool(value) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


class Importer:
    def __init__(self, ctx):
        self.ctx = ctx
        self.install = ctx.install
        self.store = ctx.store
        self.resolver = ctx.resolver
        self.state = ctx.state
        self._glass_pending: dict[str, dict] = {}

    # planning ------------------------------------------------------------------

    def candidates(self, from_machines: set[str] | None = None) -> list[Candidate]:
        """The most advanced copy of every chat pushed by other machines."""
        best: dict[str, Candidate] = {}
        for machine, index in self.store.iter_chat_indexes():
            if from_machines is not None:
                if machine not in from_machines:
                    continue
            elif machine == self.ctx.machine:
                continue
            for cid, summary in index.items():
                candidate = Candidate(machine, cid, summary)
                current = best.get(cid)
                if current is None or candidate.rank > current.rank:
                    best[cid] = candidate
        return sorted(best.values(), key=lambda c: c.rank, reverse=True)

    def plan(self, candidates: list[Candidate], project_filter: str | None = None) -> list[Plan]:
        conn = self.install.connect()
        local_headers = {h.composer_id: h for h in self.install.headers()}
        local_version = self.install.schema.composer_version or KNOWN_MAX_COMPOSER_VERSION
        imported = self.state.imported
        plans: list[Plan] = []
        missing: dict[str, list[Plan]] = {}
        for c in candidates:
            if (
                project_filter
                and project_filter.casefold()
                not in (c.summary.get("project", "") + " " + c.summary.get("name", "")).casefold()
            ):
                continue
            previous = imported.get(c.composer_id)
            local = local_headers.get(c.composer_id)
            if (
                previous
                and previous.get("fingerprint") == c.fingerprint
                and (local is not None or previous.get("copy"))
            ):
                continue
            manifest = self.store.read_manifest(c.machine, c.slug, c.composer_id)
            if manifest is None:
                warn(f"manifest for {c.composer_id} from {c.machine} is missing; skipping")
                continue
            plan = Plan(c, manifest, NEW, "not on this machine")
            source_version = manifest.get("source", {}).get("composerVersion")
            if isinstance(source_version, int) and source_version > max(
                local_version, KNOWN_MAX_COMPOSER_VERSION
            ):
                plan.action, plan.reason = (
                    SKIP,
                    (
                        f"saved by a newer Cursor (chat format v{source_version}); "
                        "update Cursor here"
                    ),
                )
                plans.append(plan)
                continue
            if exists(conn, "cursorDiskKV", f"composerData:{c.composer_id}"):
                plan.action, plan.reason = self._classify(conn, manifest, local)
            if plan.action == COPY and previous and previous.get("copy"):
                plan.action, plan.reason = SKIP, "diverged copy already imported"
            if plan.action != SKIP:
                if plan.action == COPY:
                    plan.new_id = str(uuid.uuid4())
                plan.target = (
                    self._target_from_local(local) if local else self._target_for(manifest)
                )
                if plan.target is None:
                    missing.setdefault(plan.project_key, []).append(plan)
            plans.append(plan)
        if missing:
            wanted = {
                key: (waiting[0].manifest.get("project", {}).get("basename") or "")
                for key, waiting in missing.items()
            }
            found = self.resolver.find_checkouts(wanted)
            for key, waiting in missing.items():
                loc = found.get(key)
                target = self._target_at(loc) if loc else None
                for plan in waiting:
                    plan.target = target
                    if target is None:
                        plan.action = SKIP
                        plan.reason = (
                            f"no checkout of {key} found here (open it in Cursor once, or add it "
                            "to project_paths in config.json)"
                        )
        return plans

    def _classify(self, conn, manifest: dict, local: Header | None) -> tuple[str, str]:
        cid = manifest["composerId"]
        prefix = f"bubbleId:{cid}:"
        local_ids = {k[len(prefix) :] for k in keys_with_prefix(conn, "cursorDiskKV", prefix)}
        incoming = set(manifest.get("bubbleIds") or [])
        incoming_updated = Header.from_json(manifest["header"]).updated
        local_updated = local.updated if local else 0
        if local_ids == incoming:
            if local is None:
                return REINDEX, "chat data present but missing from Cursor's list"
            if incoming_updated > local_updated:
                return UPDATE, "same messages, newer metadata"
            return SKIP, "identical"
        if incoming > local_ids:
            return UPDATE, f"{len(incoming - local_ids)} new message(s)"
        if incoming < local_ids:
            if local is None:
                return REINDEX, "chat data present but missing from Cursor's list"
            return SKIP, "this machine is ahead"
        return COPY, "continued on both machines; importing the other copy alongside"

    def _target_from_local(self, local: Header) -> Target:
        if is_global_workspace_id(local.workspace_id):
            return Target(local.workspace_id or "empty-window", None)
        location = local.workspace_location
        if location is None:
            ws = self.install.workspace(local.workspace_id)
            location = ws.location if ws else None
        return Target(local.workspace_id, location)

    def _target_at(self, loc: Location) -> Target | None:
        ws_id = workspace_storage_id(loc, self.install.host_os, self.resolver.native_path(loc))
        if ws_id is None:
            return None
        return Target(ws_id, loc, create=self.install.workspace(ws_id) is None)

    def _target_for(self, manifest: dict) -> Target | None:
        if manifest.get("global") or not manifest.get("workspace"):
            return Target("empty-window", None)
        source = parse_uri(manifest["workspace"]["uri"])
        project = manifest.get("project", {})
        key = project.get("key")
        base = (project.get("basename") or (source.basename if source else "")).casefold()
        workspaces = [
            w
            for w in self.install.workspaces()
            if w.location is not None and not w.is_workspace_file
        ]
        for ws in workspaces:
            if source is not None and ws.location.same_place(source):
                return Target(ws.id, ws.location)
        matches = []
        for ws in workspaces:
            if ws.location.is_root:
                continue
            local_project = self.resolver.resolve(ws.location)
            if local_project.key == key or (
                not (project.get("resolved") and local_project.resolved)
                and ws.location.basename.casefold() == base
            ):
                matches.append(ws)
        if not matches:
            return None
        best = min(matches, key=lambda w: (_KIND_RANK.get(w.location.kind, 3), -w.mtime))
        return Target(best.id, best.location)

    # applying ------------------------------------------------------------------

    def guard(self, force: bool = False, allow_unknown_schema: bool = False) -> None:
        if not force:
            procs = processes_using(self.install.user_dir)
            if procs:
                pids = ", ".join(str(p.pid) for p in procs)
                raise RoamError(
                    f"Cursor is running (pid {pids}). Quit it completely, then run this again. "
                    "Imported chats show up the next time Cursor starts."
                )
        schema = self.install.schema
        if not schema.writable and not allow_unknown_schema:
            raise RoamError(
                f"Refusing to write to this Cursor install: {'; '.join(schema.problems)}. "
                "Re-run with --allow-unknown-schema to try anyway (an undo journal is kept)."
            )

    def execute(
        self, plans: list[Plan], *, force: bool = False, allow_unknown_schema: bool = False
    ) -> PullReport:
        actionable = [p for p in plans if p.action != SKIP]
        report = PullReport()
        if not actionable:
            return report
        self.guard(force, allow_unknown_schema)
        index = self.install.new_index()
        self.install.close()
        journal = UndoJournal(self.ctx.undo_dir, "pull", self.install.user_dir)
        report.journal = journal.path
        writer = DbWriter(self.install.global_db, journal)
        progress = Progress("importing", len(actionable))
        try:
            writer.begin()
            writer.rollback()
            for n, plan in enumerate(actionable, 1):
                progress.update(n, plan.name)
                try:
                    writer.begin()
                    self._apply(plan, writer, index, journal)
                    writer.commit()
                    report.applied.append(plan)
                except DatabaseBusy:
                    raise
                except Exception as exc:  # one bad chat must not abort the rest
                    writer.rollback()
                    report.errors.append((plan, f"{type(exc).__name__}: {exc}"))
            writer.begin()
            self.install.__dict__.pop("workspaces_list", None)
            index.flush(writer, lambda path: DbWriter(path, journal), self.install.workspace_dbs())
            self._apply_glass(writer)
            writer.commit()
        except DatabaseBusy as exc:
            raise RoamError(f"{exc}. Is Cursor (or another tool) still running?") from exc
        finally:
            progress.done()
            writer.close()
            journal.close()
            if not journal.path.exists():
                report.journal = None
        self._record(report)
        return report

    def _mapper(self, manifest: dict, source: Location | None, dest: Location | None) -> PathMapper:
        src_os = manifest.get("source", {}).get("os") or self.install.host_os
        dst_os = self.install.host_os
        mappings = []
        if source is not None and dest is not None:
            mappings.append(Mapping(source, dest))
        home = manifest.get("source", {}).get("home")
        if home:
            mappings.append(
                Mapping(local_location(home, src_os), local_location(str(Path.home()), dst_os))
            )
        return PathMapper(mappings, src_os, dst_os)

    def _apply(self, plan: Plan, writer: DbWriter, index: ChatIndex, journal: UndoJournal) -> None:
        m = plan.manifest
        cid = m["composerId"]
        new_id = plan.new_id or cid
        target = plan.target
        assert target is not None
        host_os = self.install.host_os
        source = parse_uri(m["workspace"]["uri"]) if m.get("workspace") else None
        mapper = self._mapper(m, source, target.location)
        replacements: dict[str, str] = {}
        if new_id != cid:
            replacements[cid] = new_id
        source_ws = m.get("header", {}).get("workspaceId")
        if _is_md5(source_ws) and source_ws != target.workspace_id:
            replacements[source_ws] = target.workspace_id
        ident: dict = {"id": target.workspace_id}
        if target.location is not None:
            ident["uri"] = target.location.uri_obj(host_os)
        suffix = f" (from {plan.candidate.machine})" if new_id != cid else ""
        if target.create:
            self._create_workspace(target, journal)

        def fix_identity(value: dict) -> dict:
            current = value.get("workspaceIdentifier")
            if isinstance(current, dict) and current.get("id") != target.workspace_id:
                value["workspaceIdentifier"] = ident
            value["composerId"] = new_id
            if suffix:
                value["name"] = (value.get("name") or "Untitled") + suffix
            return value

        def edit_composer(value):
            return fix_identity(value) if isinstance(value, dict) else value

        main_key = f"composerData:{cid}"
        for key, entry in m["entries"].items():
            data = self.store.get(entry["o"])
            new_key = key.replace(cid, new_id) if new_id != cid else key
            new_key = mapper.rewrite_str(new_key)
            if entry["t"] == "text":
                data = transform_text_value(
                    data, mapper, replacements, edit_composer if key == main_key else None
                )
            writer.put("cursorDiskKV", new_key, (entry["t"], data))
        for h, entry in (m.get("content") or {}).items():
            key = f"composer.content.{h}"
            if not exists(writer.conn, "cursorDiskKV", key):
                writer.put_if_absent("cursorDiskKV", key, (entry["t"], self.store.get(entry["o"])))
        for h in (m.get("agentState") or {}).get("blobs", []):
            key = f"agentKv:blob:{h}"
            if self.store.has(h) and not exists(writer.conn, "cursorDiskKV", key):
                writer.put_if_absent("cursorDiskKV", key, ("blob", self.store.get(h)))

        header = Header.from_json(m["header"])
        header.composer_id = new_id
        header.workspace_id = target.workspace_id
        value = json.loads(transform_text_value(dump_json(header.value), mapper, replacements))
        if not isinstance(value.get("workspaceIdentifier"), dict):
            value["workspaceIdentifier"] = ident
        header.value = fix_identity(value)
        index.register(header, writer)
        plan.header = header
        self._write_transcripts(plan, mapper, new_id, journal)
        if m.get("glassProject"):
            self._glass_pending[new_id] = m

    def _create_workspace(self, target: Target, journal: UndoJournal) -> None:
        ws_dir = self.install.workspace_storage / target.workspace_id
        if ws_dir.exists() or target.location is None:
            return
        ws_dir.mkdir(parents=True)
        journal.created(ws_dir)
        key = "workspace" if target.location.inner_path.endswith(".code-workspace") else "folder"
        (ws_dir / "workspace.json").write_text(
            json.dumps({key: target.location.uri}), encoding="utf-8"
        )
        init_kv_db(ws_dir / "state.vscdb")
        target.create = False
        self.install.__dict__.pop("workspaces_list", None)

    def _mkdirs(self, directory: Path, journal: UndoJournal) -> None:
        missing = []
        current = directory
        while not current.exists():
            missing.append(current)
            if current.parent == current:
                break
            current = current.parent
        if missing:
            directory.mkdir(parents=True, exist_ok=True)
            journal.created(missing[-1])

    def _write_transcripts(
        self, plan: Plan, mapper: PathMapper, new_id: str, journal: UndoJournal
    ) -> None:
        files = plan.manifest.get("transcript") or {}
        target = plan.target
        if not files or target is None:
            return
        roots = self.install.transcript_roots(target.location)
        name = project_dir_name(target.location, target.workspace_id, self.install.host_os)
        directory = roots[0] / name / "agent-transcripts" / new_id
        cid = plan.manifest["composerId"]
        replacements = {cid: new_id} if new_id != cid else {}
        for rel, sha in files.items():
            dest = directory / rel.replace(cid, new_id)
            try:
                if dest.exists():
                    continue
                data = self.store.get(sha)
                if replacements or not mapper.identity:
                    lines = data.split(b"\n")
                    data = b"\n".join(
                        transform_text_value(line, mapper, replacements) if line.strip() else line
                        for line in lines
                    )
                self._mkdirs(dest.parent, journal)
                dest.write_bytes(data)
                journal.created(dest)
            except OSError as exc:
                warn(f"could not write transcript {dest}: {exc}")

    def _apply_glass(self, writer: DbWriter) -> None:
        if not self._glass_pending:
            return
        projects = get_json(writer.conn, "ItemTable", "glass.localAgentProjects.v1")
        if not isinstance(projects, list):
            return
        keys = {}
        for project in projects:
            if not isinstance(project, dict):
                continue
            loc = parse_uri_obj((project.get("workspace") or {}).get("uri"))
            if loc is not None:
                keys[project.get("id")] = self.resolver.resolve(loc).key
        key_name = "glass.localAgentProjectMembership.v1"
        membership = get_json(writer.conn, "ItemTable", key_name)
        membership = membership if isinstance(membership, dict) else {}
        changed = False
        for new_id, manifest in self._glass_pending.items():
            wanted = manifest.get("project", {}).get("key")
            for project_id, key in keys.items():
                if key == wanted and membership.get(new_id) != project_id:
                    membership[new_id] = project_id
                    changed = True
                    break
        if changed:
            writer.put("ItemTable", key_name, ("text", dump_json(membership)))
        self._glass_pending.clear()

    def _record(self, report: PullReport) -> None:
        if not report.applied:
            return
        conn = self.install.connect()
        days = self.ctx.config.agent_state_days
        now = int(time.time() * 1000)
        for plan in report.applied:
            header = plan.header
            entry = {
                "machine": plan.candidate.machine,
                "fingerprint": plan.candidate.fingerprint,
                "at": now,
            }
            if plan.new_id:
                entry["copy"] = plan.new_id
            elif header is not None:
                entry["localFingerprint"] = fingerprint(
                    conn, header, wants_agent_state(header, days, False, now)
                )
            self.state.imported[plan.candidate.composer_id] = entry
