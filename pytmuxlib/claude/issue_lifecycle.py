"""Claude process identity shared by the claim client and the lifecycle hooks."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess

from pytmuxlib import proc


def _processes():
    if os.name == "nt":
        names, children = proc._win_proc_table() or ({}, {})
        parents = {pid: parent for parent, pids in children.items() for pid in pids}
        return {pid: (parents.get(pid, 0), name, "") for pid, name in names.items()}
    listing = subprocess.run(
        ["ps", "-ax", "-o", "pid=,ppid=,stat=,lstart=,comm="],
        capture_output=True, text=True, errors="replace", timeout=2, check=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    processes = {}
    for line in listing.stdout.splitlines():
        parts = line.split(None, 8)
        if len(parts) == 9 and not parts[2].startswith("Z"):
            pid, parent = map(int, parts[:2])
            processes[pid] = (parent, parts[8], " ".join(parts[3:8]))
    return processes


def _windows_birth(pid):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
    handle = kernel.OpenProcess(0x101000, False, pid)  # synchronize + limited query
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if kernel.WaitForSingleObject(handle, 0) != 258:  # WAIT_TIMEOUT = running
            return None
        if kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        return None
    finally:
        kernel.CloseHandle(handle)


def _generation(pid, processes):
    if pid not in processes:
        return None
    _, _, birth = processes[pid]
    if os.name == "nt":
        birth = _windows_birth(pid)
    if birth and proc.is_alive(pid):
        return hashlib.sha256(f"{pid}:{birth}".encode("ascii")).hexdigest()
    return None


def _is_claude(pid, name):
    executable = os.path.basename(name).lower()
    if executable in {"claude", "claude.exe"}:
        return True
    if executable in {"node", "node.exe"} or re.fullmatch(r"\d+\.\d+\.\d+", executable):
        command = (proc.command_line(pid) or "").replace("\\", "/")
        return bool(re.search(r"/(?:@anthropic-ai/claude-code/cli\.js|claude/versions/\d+\.\d+\.\d+)(?:[\s\x22]|$)",
                              command))
    return False


def find_run(caller_pid, shell_pid):
    """Find the closest Claude ancestor in this pane's process tree."""
    table = _processes()
    seen = set()
    run = None
    while caller_pid in table and caller_pid not in seen:
        if caller_pid == shell_pid:
            return run
        seen.add(caller_pid)
        if run is None and _is_claude(caller_pid, table[caller_pid][1]):
            stamp = _generation(caller_pid, table)
            if stamp:
                run = caller_pid, stamp
        caller_pid = table[caller_pid][0]
    return None


def still_running(pids):
    table = _processes()
    return {pid: _generation(pid, table) for pid in pids}


def report(event, env):
    """A hook reports on its own process ancestry through authenticated IPC."""
    import asyncio
    from pytmuxlib.issue_registration import local_request

    if env.get("PYTMUX") and env.get("PYTMUX_PANE_REF"):
        asyncio.run(local_request(event, env=env))
