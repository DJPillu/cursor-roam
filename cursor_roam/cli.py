"""Command-line interface."""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

from . import __version__, workflows
from .console import ago, human_size, info, table, truncate, warn
from .context import Context, load_context
from .errors import RoamError
from .hosts.process import processes_using

EPILOG = """\
typical setup (once per machine):
  cursor-roam init --remote git@github.com:<you>/cursor-roam-data.git
daily use:
  cursor-roam sync       pull new chats (when Cursor is closed) and push yours
  cursor-roam launch     pull, start Cursor, push when it exits
"""


# commands -----------------------------------------------------------------------


def cmd_init(ctx: Context, args) -> int:
    from .backends import make_backend
    from .datastore import DataStore
    from .settings import Config

    config = ctx.config if ctx.initialized else Config(machine=args.machine or ctx.config.machine)
    if args.machine:
        config.machine = args.machine
    if not config.install_id:
        config.install_id = uuid.uuid4().hex
    if args.folder:
        config.backend, config.data_dir, config.remote = (
            "folder",
            str(Path(args.folder).expanduser()),
            None,
        )
    else:
        config.backend = "git"
        config.data_dir = config.data_dir or str(ctx.home / "data")
        if args.remote:
            config.remote = args.remote
    if args.agent_state_days is not None:
        config.agent_state_days = args.agent_state_days
    if args.cursor_user_dir:
        config.cursor_user_dir = args.cursor_user_dir
    backend = make_backend(config)
    backend.init()
    store = DataStore(config.data_path)
    store.init()
    store.check_format()
    owner = store.machine_info(config.machine).get("installId")
    if owner and owner != config.install_id:
        base = config.machine
        n = 2
        while store.machine_info(f"{base}-{n}").get("installId") not in (None, config.install_id):
            n += 1
        config.machine = f"{base}-{n}"
        warn(f"machine name {base!r} is taken in the sync data; using {config.machine!r}")
    ctx.home.mkdir(parents=True, exist_ok=True)
    config.save(ctx.home)
    info(f"cursor-roam is set up as machine {config.machine!r}.")
    info(f"  data: {backend.describe()}")
    info(f"  config: {ctx.home / 'config.json'}")
    if config.backend == "git" and not config.remote:
        info(
            "  no git remote set: data stays local until you run `cursor-roam init --remote <url>`"
        )
    info("Next: `cursor-roam push` to upload your chats, `cursor-roam pull` on your other machine.")
    return 0


def cmd_doctor(ctx: Context, args) -> int:
    from .chats.discover import discover
    from .hosts.platform import current_os, is_wsl
    from .hosts.wsl import list_distros

    install = ctx.install
    info(f"cursor-roam {__version__} on {current_os()}{' (WSL)' if is_wsl() else ''}")
    info(f"machine name:     {ctx.machine}{'' if ctx.initialized else '  (not initialized)'}")
    info(f"Cursor user dir:  {install.user_dir}")
    if not install.exists():
        info("Cursor data:      NOT FOUND")
        install.require()
    info(f"Cursor version:   {install.cursor_version or 'unknown'} (app on {install.host_os})")
    size = install.global_db.stat().st_size
    info(f"chat database:    {human_size(size)}")
    schema = install.schema
    status = "supported" if schema.writable else "READ-ONLY: " + "; ".join(schema.problems)
    info(f"storage layout:   {schema.fingerprint} ({status})")
    running = processes_using(install.user_dir)
    if running:
        pids = ", ".join(str(p.pid) for p in running)
        info(f"Cursor running:   yes (pid {pids}); pull waits until Cursor is closed")
    else:
        info("Cursor running:   no")
    refs = discover(install)
    kinds: dict[str, int] = {}
    for ref in refs:
        kind = ref.location.kind if ref.location else "no folder"
        kinds[kind] = kinds.get(kind, 0) + 1
    breakdown = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items(), key=lambda x: -x[1]))
    subagents = sum(1 for r in refs if r.header.is_subagent)
    archived = sum(1 for r in refs if r.header.is_archived)
    info(f"chats:            {len(refs)} ({breakdown}); {subagents} subagent, {archived} archived")
    distros = list_distros()
    if distros:
        info("WSL distros:      " + ", ".join(f"{d.name} ({d.home() or '?'})" for d in distros))
    info(f"cursor home:      {install.cursor_home}")
    if ctx.initialized:
        info(f"sync data:        {ctx.backend.describe()}")
        machines = ctx.store.machines()
        if machines:
            parts = []
            for machine in machines:
                m = ctx.store.machine_info(machine)
                parts.append(
                    f"{machine} ({m.get('os', '?')}, {m.get('chats', 0)} chats, "
                    f"pushed {ago(m.get('lastPush'))})"
                )
            info("machines:         " + "; ".join(parts))
    else:
        info("sync data:        not set up (run `cursor-roam init`)")
    return 0


def cmd_workspaces(ctx: Context, args) -> int:
    from .chats.discover import discover, group_by_workspace

    groups = group_by_workspace(discover(ctx.install))
    rows = []
    for n, group in enumerate(groups, 1):
        project = ctx.resolver.resolve(group.location).key if group.location else "-"
        latest = max(r.header.updated for r in group.refs)
        short = sorted(i[:8] for i in group.workspace_ids)
        ids = ",".join(short[:2]) + (f" +{len(short) - 2}" if len(short) > 2 else "") or "-"
        rows.append(
            [n, group.kind, truncate(group.label, 48), len(group.refs), ago(latest), project, ids]
        )
    table(rows, ["#", "kind", "folder", "chats", "updated", "project", "storage id"])
    ctx.save_state()
    return 0


def cmd_list(ctx: Context, args) -> int:
    refs = workflows.select_refs(ctx, args.workspace, include_archived=args.archived)
    if not args.subagents:
        refs = [r for r in refs if not r.header.is_subagent]
    rows = []
    for ref in refs[: args.limit or None]:
        where = ref.location.label() if ref.location else "(no folder)"
        flags = ("A" if ref.header.is_archived else "") + ("S" if ref.header.is_subagent else "")
        rows.append(
            [
                ref.composer_id[:8],
                ago(ref.header.updated),
                flags,
                truncate(ref.header.name, 50),
                truncate(where, 40),
            ]
        )
    table(rows, ["id", "updated", "", "name", "workspace"])
    info(f"{len(refs)} chat(s)")
    return 0


def cmd_push(ctx: Context, args) -> int:
    ctx.require_init()
    refs = workflows.select_refs(ctx, args.workspace)
    if args.select:
        refs = workflows.pick_interactively(refs)
    return workflows.push_chats(
        ctx,
        refs,
        agent_state_days=args.agent_state_days,
        dry_run=args.dry_run,
        fetch=not args.no_fetch,
        publish=not args.no_publish,
    )


def cmd_pull(ctx: Context, args) -> int:
    ctx.require_init()
    return workflows.pull_chats(
        ctx,
        project=args.project,
        from_machines=set(args.from_machine) if args.from_machine else None,
        dry_run=args.dry_run,
        force=args.force,
        allow_unknown_schema=args.allow_unknown_schema,
        verbose=args.verbose,
        fetch=not args.no_fetch,
    )


def cmd_sync(ctx: Context, args) -> int:
    ctx.require_init()
    return workflows.sync_all(
        ctx,
        force=args.force,
        allow_unknown_schema=args.allow_unknown_schema,
        include_config=not args.no_config,
        verbose=args.verbose,
    )


def cmd_launch(ctx: Context, args) -> int:
    from .launch import launch

    ctx.require_init()
    return launch(ctx, args)


def cmd_watch(ctx: Context, args) -> int:
    from .watch import watch

    ctx.require_init()
    return watch(ctx, args.interval)


def cmd_link(ctx: Context, args) -> int:
    from .chats.discover import discover, group_by_workspace, select_groups

    ctx.require_init()
    if args.list or not args.selector:
        if not ctx.config.links:
            info("No links. Usage: cursor-roam link <workspace> <project-key>")
        for uri, key in sorted(ctx.config.links.items()):
            info(f"{key:40}  {uri}")
        return 0
    groups = select_groups(group_by_workspace(discover(ctx.install)), args.selector)
    groups = [g for g in groups if g.location is not None]
    if len(groups) != 1:
        raise RoamError(f"{args.selector!r} matches {len(groups)} workspaces; be more specific.")
    uri = groups[0].location.uri
    if args.remove:
        ctx.config.links.pop(uri, None)
        info(f"removed link for {groups[0].label}")
    else:
        if not args.project:
            raise RoamError("Give the project key, e.g. github.com/owner/repo")
        from .identity.project import normalize_remote

        key = (
            normalize_remote(args.project)
            if ("://" in args.project or "@" in args.project)
            else args.project.lower()
        )
        ctx.config.links[uri] = key
        info(f"{groups[0].label} -> {key}")
    ctx.config.save(ctx.home)
    return 0


def cmd_undo(ctx: Context, args) -> int:
    from .store.journal import list_journals, read_header, undo

    journals = list_journals(ctx.undo_dir)
    if args.list or not journals:
        if not journals:
            info("No undo journals.")
        for path in journals:
            header = read_header(path)
            info(f"{path.name}  ({header.get('user_dir', '?')})")
        return 0
    if args.journal:
        matches = [p for p in journals if p.name.startswith(args.journal)]
        if len(matches) != 1:
            raise RoamError(
                f"{args.journal!r} matches {len(matches)} journals; see `cursor-roam undo --list`."
            )
        path = matches[0]
    else:
        path = journals[0]
    header = read_header(path)
    from .hosts.process import processes_using

    if processes_using(Path(header.get("user_dir", str(ctx.install.user_dir)))) and not args.force:
        raise RoamError("Cursor is running. Quit it completely before undoing.")
    restored = undo(path)
    info(f"restored {restored} change(s) from {path.name}")
    return 0


def cmd_config(ctx: Context, args) -> int:
    ctx.require_init()
    sync = workflows.config_sync(ctx)
    action = args.config_action
    if action == "status":
        return sync.status()
    if action == "push":
        ctx.backend.pull()
        sync.push(dry_run=args.dry_run)
        if not args.dry_run:
            ctx.backend.publish(f"{ctx.machine}: config push")
        return 0
    if action == "pull":
        ctx.backend.pull()
        sync.pull(dry_run=args.dry_run)
        return 0
    if action == "os-only":
        sync.os_only(args.path, args.key)
        return 0
    if action == "secret":
        if args.secret_action == "list":
            for name in sorted(ctx.secrets.values):
                info(name)
            return 0
        value = args.value if args.value is not None else input(f"value for {args.name}: ")
        ctx.secrets.values[args.name] = value
        ctx.secrets.save()
        info(f"saved {args.name}; run `cursor-roam config pull` to apply it")
        return 0
    raise RoamError(f"unknown config action {action}")


# parser -------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cursor-roam",
        description="Sync Cursor chats and user-level config across Windows/WSL, macOS and Linux.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"cursor-roam {__version__}")
    parser.add_argument("--cursor-user-dir", help="Cursor 'User' data directory to operate on")
    parser.add_argument("--home", help="cursor-roam home (default ~/.cursor-roam)")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p = sub.add_parser("init", help="set up syncing on this machine")
    p.add_argument("--remote", help="private git remote for the sync data")
    p.add_argument(
        "--folder", help="use a synced folder (OneDrive/iCloud/Syncthing) instead of git"
    )
    p.add_argument("--machine", help="name for this machine in the sync data")
    p.add_argument(
        "--agent-state-days",
        type=int,
        help="sync agent state for chats active in the last N days (-1 all, 0 none)",
    )
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("doctor", help="show what cursor-roam sees on this machine")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("workspaces", help="list workspaces that have chats")
    p.set_defaults(func=cmd_workspaces)

    p = sub.add_parser("list", help="list chats")
    p.add_argument(
        "-w", "--workspace", help="workspace number, storage id, path substring or 'global'"
    )
    p.add_argument("-n", "--limit", type=int, default=50)
    p.add_argument("--archived", action="store_true", help="include archived chats")
    p.add_argument("--subagents", action="store_true", help="include subagent chats")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("push", help="export chats to the sync data and upload")
    p.add_argument("-w", "--workspace", help="only chats of this workspace")
    p.add_argument("--select", action="store_true", help="pick chats interactively")
    p.add_argument("--agent-state-days", type=int, help="override agent_state_days for this run")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-fetch", action="store_true", help="do not pull remote changes first")
    p.add_argument("--no-publish", action="store_true", help="export but do not commit/upload")
    p.set_defaults(func=cmd_push)

    p = sub.add_parser("pull", help="download and import chats from your other machines")
    p.add_argument("--project", help="only chats whose project key or name contains this text")
    p.add_argument(
        "--from",
        dest="from_machine",
        action="append",
        help="only from this machine (repeatable; may name this machine)",
    )
    p.add_argument("--dry-run", action="store_true", help="show what would be imported")
    p.add_argument("--no-fetch", action="store_true")
    p.add_argument(
        "--force", action="store_true", help="write even if Cursor seems to be running (dangerous)"
    )
    p.add_argument("--allow-unknown-schema", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("sync", help="pull (if Cursor is closed) then push chats and config")
    p.add_argument("--force", action="store_true")
    p.add_argument("--allow-unknown-schema", action="store_true")
    p.add_argument("--no-config", action="store_true", help="skip config sync")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("launch", help="pull, start Cursor, push after it exits")
    p.add_argument("cursor_args", nargs=argparse.REMAINDER, help="arguments passed to Cursor")
    p.set_defaults(func=cmd_launch)

    p = sub.add_parser("watch", help="keep pushing while Cursor runs; pull when it is closed")
    p.add_argument("--interval", type=int, default=120, help="seconds between checks")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("link", help="tie a workspace (e.g. SSH) to a project key")
    p.add_argument("selector", nargs="?", help="workspace number/id/path from `workspaces`")
    p.add_argument("project", nargs="?", help="project key or git remote URL")
    p.add_argument("--remove", action="store_true")
    p.add_argument("--list", action="store_true")
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("undo", help="revert the most recent (or a named) import")
    p.add_argument("journal", nargs="?", help="journal name prefix (default: latest)")
    p.add_argument("--list", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_undo)

    p = sub.add_parser("config", help="sync user-level Cursor config (skills, rules, MCP, ...)")
    csub = p.add_subparsers(dest="config_action", metavar="<action>", required=True)
    c = csub.add_parser("status", help="compare local config with the sync data")
    c = csub.add_parser("push", help="upload local config")
    c.add_argument("--dry-run", action="store_true")
    c = csub.add_parser("pull", help="apply config from other machines")
    c.add_argument("--dry-run", action="store_true")
    c = csub.add_parser("os-only", help="keep a JSON key out of other operating systems")
    c.add_argument("path", help="synced path, e.g. home/.cursor/mcp.json")
    c.add_argument("key", help="dotted key, e.g. mcpServers.my-server")
    c = csub.add_parser("secret", help="manage secrets scrubbed from mcp.json")
    ssub = c.add_subparsers(dest="secret_action", required=True)
    s = ssub.add_parser("set")
    s.add_argument("name")
    s.add_argument("value", nargs="?")
    ssub.add_parser("list")
    p.set_defaults(func=cmd_config)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        ctx = load_context(args.cursor_user_dir, args.home)
        return int(args.func(ctx, args) or 0)
    except RoamError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
