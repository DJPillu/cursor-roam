"""Detect running Cursor instances, so we never write to a database Cursor has open."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .platform import (
    LINUX,
    MACOS,
    WINDOWS,
    current_os,
    cursor_host_os,
    is_default_user_dir,
    is_wsl,
)

_USER_DATA_DIR = re.compile(r'--user-data-dir(?:=|\s+)(?:"([^"]+)"|(\S+))')

_PS_QUERY = (
    "Get-CimInstance Win32_Process -Filter \"Name='Cursor.exe'\" | "
    "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
)


@dataclass(frozen=True)
class CursorProcess:
    pid: int
    cmdline: str | None

    @property
    def user_data_dir(self) -> str | None:
        if not self.cmdline:
            return None
        m = _USER_DATA_DIR.search(self.cmdline)
        return (m.group(1) or m.group(2)) if m else None


_NODE_SCRIPT = re.compile(r"[\\/]resources[\\/]app[\\/]\S*\.[cm]?js\b")


def is_main_process(cmdline: str) -> bool:
    """False for Electron helpers and for Cursor running its own scripts in Node mode."""
    low = cmdline.lower()
    if "--type=" in low or "crashpad" in low:
        return False
    return not _NODE_SCRIPT.search(low)


def _run(cmd: list[str], timeout: float = 30) -> str | None:
    try:
        out = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def parse_powershell_json(text: str) -> list[CursorProcess]:
    text = text.strip()
    if not text:
        return []
    data = json.loads(text)
    if isinstance(data, dict):
        data = [data]
    procs = []
    for item in data:
        cmd = item.get("CommandLine")
        if cmd is None or is_main_process(cmd):
            procs.append(CursorProcess(int(item["ProcessId"]), cmd))
    return procs


def _windows_processes(powershell: str) -> list[CursorProcess] | None:
    out = _run([powershell, "-NoProfile", "-NonInteractive", "-Command", _PS_QUERY])
    if out is None:
        return None
    try:
        return parse_powershell_json(out)
    except (ValueError, KeyError, TypeError):
        return None


def _tasklist_processes(tasklist: str) -> list[CursorProcess]:
    out = _run([tasklist, "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq Cursor.exe"]) or ""
    procs = []
    for line in out.splitlines():
        parts = line.strip().strip('"').split('","')
        if len(parts) > 1 and parts[0].lower() == "cursor.exe" and parts[1].isdigit():
            procs.append(CursorProcess(int(parts[1]), None))
    return procs


def parse_ps_output(text: str, os_name: str) -> list[CursorProcess]:
    procs = []
    for line in text.splitlines():
        pid_text, _, cmd = line.strip().partition(" ")
        cmd = cmd.strip()
        if not pid_text.isdigit() or not cmd or not is_main_process(cmd):
            continue
        if os_name == MACOS:
            if "/Contents/MacOS/Cursor" in cmd and "Helper" not in cmd:
                procs.append(CursorProcess(int(pid_text), cmd))
        elif os.path.basename(cmd.split(" ", 1)[0]) in ("cursor", "Cursor"):
            procs.append(CursorProcess(int(pid_text), cmd))
    return procs


def list_cursor_processes(user_dir: Path | None = None) -> list[CursorProcess]:
    """Main Cursor processes visible from here (helpers and renderers excluded)."""
    host = cursor_host_os(user_dir) if user_dir is not None else current_os()
    if current_os() == WINDOWS:
        procs = _windows_processes("powershell")
        return procs if procs is not None else _tasklist_processes("tasklist")
    if host == WINDOWS and is_wsl():
        procs = _windows_processes("powershell.exe")
        return procs if procs is not None else _tasklist_processes("tasklist.exe")
    return parse_ps_output(_run(["ps", "-A", "-o", "pid=", "-o", "args="]) or "", current_os())


def _norm(path: str, host_os: str) -> str:
    p = path.replace("\\", "/").rstrip("/")
    m = re.match(r"^/mnt/([a-zA-Z])(/.*)?$", p)
    if m:
        p = f"{m.group(1)}:{m.group(2) or ''}"
    return p if host_os == LINUX else p.casefold()


def _windows_image_name(pid: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def pid_is_cursor(pid: int, host_os: str) -> bool:
    if current_os() == WINDOWS:
        name = _windows_image_name(pid)
        return bool(name) and os.path.basename(name).lower() == "cursor.exe"
    if host_os == WINDOWS and is_wsl():
        out = _run(["tasklist.exe", "/FO", "CSV", "/NH", "/FI", f"PID eq {pid}"]) or ""
        return "cursor.exe" in out.lower()
    out = _run(["ps", "-p", str(pid), "-o", "comm="]) or ""
    return "cursor" in out.lower()


def lock_owner(user_dir: Path) -> int | None:
    """PID recorded in ``<user-data-dir>/code.lock`` if that process is a live Cursor."""
    lock = Path(user_dir).parent / "code.lock"
    try:
        pid = int(lock.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if pid_is_cursor(pid, cursor_host_os(user_dir)) else None


def processes_using(user_dir: Path) -> list[CursorProcess]:
    """Cursor processes that have ``user_dir`` open (unknown command lines count as a match)."""
    user_dir = Path(os.path.abspath(user_dir))
    host = cursor_host_os(user_dir)
    root = _norm(str(user_dir.parent), host)
    default = is_default_user_dir(user_dir)
    matches = []
    for proc in list_cursor_processes(user_dir):
        if proc.cmdline is None:
            matches.append(proc)
            continue
        udd = proc.user_data_dir
        if udd is not None and not os.path.isabs(udd) and host == current_os():
            udd = os.path.abspath(udd)
        if (udd is None and default) or (udd is not None and _norm(udd, host) == root):
            matches.append(proc)
    owner = lock_owner(user_dir)
    if owner is not None and all(p.pid != owner for p in matches):
        matches.append(CursorProcess(owner, None))
    return matches
