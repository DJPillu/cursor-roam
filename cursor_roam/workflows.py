"""Push/pull/sync building blocks shared by the CLI, ``launch`` and ``watch``."""

from __future__ import annotations

import time

from .console import ago, human_size, info, table, truncate, warn
from .context import Context
from .errors import RoamError
from .hosts.process import processes_using


def cursor_running(ctx: Context) -> bool:
    return bool(processes_using(ctx.install.user_dir))


def select_refs(ctx: Context, selector: str | None = None, include_archived: bool = True):
    from .chats.discover import discover, group_by_workspace, select_groups

    refs = discover(ctx.install)
    if not include_archived:
        refs = [r for r in refs if not r.header.is_archived]
    if selector:
        groups = select_groups(group_by_workspace(refs), selector)
        if not groups:
            raise RoamError(f"No workspace matches {selector!r}. See `cursor-roam workspaces`.")
        wanted = {id(r) for g in groups for r in g.refs}
        refs = [r for r in refs if id(r) in wanted]
    return refs


def pick_interactively(refs):
    for n, ref in enumerate(refs, 1):
        info(f"{n:4}  {ago(ref.header.updated):>9}  {truncate(ref.header.name, 60)}")
    answer = input("Chats to push (e.g. 1,3,5-8 or 'all'): ").strip().lower()
    if answer in ("", "all", "a"):
        return refs
    chosen: set[int] = set()
    for part in answer.replace(" ", "").split(","):
        if "-" in part:
            lo, hi = part.split("-", 1)
            chosen.update(range(int(lo), int(hi) + 1))
        elif part:
            chosen.add(int(part))
    return [r for n, r in enumerate(refs, 1) if n in chosen]


def push_chats(
    ctx: Context,
    refs=None,
    *,
    agent_state_days: int | None = None,
    dry_run: bool = False,
    fetch: bool = True,
    publish: bool = True,
    quiet: bool = False,
) -> int:
    from .chats.export import Pusher

    ctx.install.refresh()
    refs = select_refs(ctx) if refs is None else refs
    if fetch:
        ctx.backend.pull()
    ctx.store.check_format()
    days = ctx.config.agent_state_days if agent_state_days is None else agent_state_days
    started = time.monotonic()
    report = Pusher(ctx).run(refs, days, dry_run=dry_run)
    if dry_run:
        info(f"would export {len(report.exported)} chat(s); {report.unchanged} unchanged")
        return 0
    if report.exported or not quiet:
        extra = f", {report.skipped_imported} imported unchanged" if report.skipped_imported else ""
        info(
            f"exported {len(report.exported)} chat(s) ({report.unchanged} unchanged{extra}); "
            f"{report.objects} new object(s), {human_size(report.bytes)} "
            f"in {time.monotonic() - started:.0f}s"
        )
    if publish:
        ctx.backend.publish(f"{ctx.machine}: push {len(report.exported)} chat(s)")
    ctx.save_state()
    return 0


def print_plans(plans, verbose: bool = False) -> None:
    from .chats.importer import SKIP

    actionable = [p for p in plans if p.action != SKIP]
    if actionable:
        rows = []
        for p in actionable:
            where = p.target.location.label() if p.target and p.target.location else "(no folder)"
            if p.target and p.target.create:
                where += " [new workspace]"
            rows.append(
                [p.action, p.candidate.machine, truncate(p.name, 44), truncate(where, 44), p.reason]
            )
        table(rows, ["action", "from", "chat", "into", "why"])
    skipped = [p for p in plans if p.action == SKIP]
    if verbose:
        for p in skipped:
            info(f"  skip  {truncate(p.name, 50)}: {p.reason}")
        return
    reasons: dict[str, int] = {}
    for p in skipped:
        reasons[p.reason] = reasons.get(p.reason, 0) + 1
    for reason, n in sorted(reasons.items(), key=lambda x: -x[1]):
        info(f"  skipped {n}: {reason}")


def pull_chats(
    ctx: Context,
    *,
    project: str | None = None,
    from_machines: set[str] | None = None,
    dry_run: bool = False,
    force: bool = False,
    allow_unknown_schema: bool = False,
    verbose: bool = False,
    fetch: bool = True,
    quiet: bool = False,
) -> int:
    from .chats.importer import SKIP, Importer

    ctx.install.refresh()
    if fetch:
        ctx.backend.pull()
    ctx.store.check_format()
    importer = Importer(ctx)
    plans = importer.plan(importer.candidates(from_machines), project)
    ctx.save_state()
    actionable = [p for p in plans if p.action != SKIP]
    if actionable or not quiet:
        print_plans(plans, verbose)
    if not actionable:
        if not quiet:
            info("Nothing to import.")
        return 0
    if dry_run:
        info(f"dry run: {len(actionable)} chat(s) would be imported")
        return 0
    report = importer.execute(plans, force=force, allow_unknown_schema=allow_unknown_schema)
    ctx.save_state()
    for plan, error in report.errors:
        warn(f"failed to import {plan.name!r}: {error}")
    info(f"imported {len(report.applied)} chat(s). Start Cursor to see them.")
    if report.journal:
        info(f"undo with: cursor-roam undo {report.journal.name}")
    return 1 if report.errors else 0


def config_sync(ctx: Context):
    from .config_sync.sync import ConfigSync

    return ConfigSync(ctx)


def sync_all(
    ctx: Context,
    *,
    force: bool = False,
    allow_unknown_schema: bool = False,
    include_config: bool = True,
    verbose: bool = False,
    pull: bool = True,
    push: bool = True,
    quiet: bool = False,
) -> int:
    """Fetch once, import (if Cursor is closed), export, then publish once."""
    status = 0
    ctx.backend.pull()
    use_config = include_config and ctx.config.config_sync.enabled
    if pull:
        if cursor_running(ctx) and not force:
            if not quiet:
                info("Cursor is running: chat import waits until it is closed.")
        else:
            status |= pull_chats(
                ctx,
                force=force,
                allow_unknown_schema=allow_unknown_schema,
                verbose=verbose,
                fetch=False,
                quiet=quiet,
            )
        if use_config:
            config_sync(ctx).pull(dry_run=False, quiet=quiet)
    if push:
        status |= push_chats(ctx, fetch=False, publish=False, quiet=quiet)
        if use_config:
            config_sync(ctx).push(dry_run=False, quiet=quiet)
    ctx.backend.publish(f"{ctx.machine}: sync")
    ctx.save_state()
    return status
