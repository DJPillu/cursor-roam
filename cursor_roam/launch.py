"""``cursor-roam launch``: pull, start Cursor, wait for it to exit, push."""

from __future__ import annotations

import subprocess
import time

from .console import info, warn
from .context import Context
from .errors import RoamError
from .hosts.platform import WINDOWS, current_os, cursor_launch_command, is_default_user_dir
from .workflows import cursor_running, sync_all

POLL_SECONDS = 5
START_TIMEOUT = 120


def _start_cursor(ctx: Context, extra: list[str]) -> None:
    command = cursor_launch_command()
    if command is None:
        raise RoamError(
            "Could not find the Cursor app. Start it yourself and use `cursor-roam watch`."
        )
    args = list(extra)
    if not is_default_user_dir(ctx.install.user_dir):
        args = ["--user-data-dir", str(ctx.install.user_dir.parent), *args]
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if current_os() == WINDOWS:
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(command + args, **kwargs)


def wait_for_cursor(ctx: Context, running: bool, timeout: float | None) -> bool:
    deadline = None if timeout is None else time.monotonic() + timeout
    while cursor_running(ctx) != running:
        if deadline is not None and time.monotonic() > deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


def launch(ctx: Context, args) -> int:
    extra = [a for a in (args.cursor_args or []) if a != "--"]
    if cursor_running(ctx):
        info(
            "Cursor is already running. Pushing now; chats are imported on the next "
            "`sync` while it is closed."
        )
        return sync_all(ctx, pull=False)
    try:
        sync_all(ctx, push=False)
    except RoamError as exc:
        warn(f"pull failed, starting Cursor anyway: {exc}")
    _start_cursor(ctx, extra)
    if not wait_for_cursor(ctx, True, START_TIMEOUT):
        warn("Cursor did not appear to start; not waiting for it.")
        return 1
    info("Cursor is running. Leave this window open; your chats are pushed when Cursor exits.")
    try:
        wait_for_cursor(ctx, False, None)
    except KeyboardInterrupt:
        info("Stopped waiting; pushing now.")
    return sync_all(ctx, pull=False)
