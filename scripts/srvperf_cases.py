"""pytmux-993 선택형 서버 측정. 진입점과 사용법은 srvperf.py 머리말에 있다."""
from __future__ import annotations

import asyncio
import gc
import inspect
import os
import platform
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import perf_workloads as wl
from srvperf import COLS, REFERENCE_BOXES, ROWS, _summ, box_id

CLAUDE_COLS, CLAUDE_ROWS = 65, 16

PARSER_CASES = {
    "parser-box": "상자 문자",
    "parser-korean": "한글",
    "parser-mixed": "한글과 영문",
    "parser-claude": "Claude 화면",
}
CASES = {
    **PARSER_CASES,
    "flush-claude-front": "앞 탭의 바쁜 Claude 패널 16개",
    "flush-claude-back": "뒤 탭의 바쁜 Claude 패널 16개",
    "autorename": "자동 이름을 쓰는 탭 20개",
    "search-100k": "스크롤백 10만 행 전체 검색",
    "state-10k": "스크롤백 1만 행 내보내기와 복원",
    "state-100k": "스크롤백 10만 행 내보내기와 복원",
}

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32")
    _kernel.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel.QueryProcessCycleTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_ulonglong)]
    _kernel.QueryProcessCycleTime.restype = wintypes.BOOL


def process_cycles():
    if sys.platform == "win32":
        cycles = ctypes.c_ulonglong()
        if _kernel.QueryProcessCycleTime(_kernel.GetCurrentProcess(), ctypes.byref(cycles)):
            return cycles.value
    return None


class Unmeasurable(Exception):
    pass


async def resolved(value):
    return await value if inspect.isawaitable(value) else value


def new_pane(*, pid=-1, cols=COLS, rows=ROWS, history_limit=None):
    from pytmuxlib.model import Pane

    return Pane(pid=pid, fd=-1, cols=cols, rows=rows, history_limit=history_limit)


async def timed(fn, *args):
    cycles = process_cycles()
    cpu = time.process_time()
    start = time.perf_counter()
    result = await resolved(fn(*args))
    ms = (time.perf_counter() - start) * 1000
    cpu_ms = (time.process_time() - cpu) * 1000
    end_cycles = process_cycles()
    metrics = {"wall_ms": (ms, "ms", "lower"), "cpu_ms": (cpu_ms, "ms", "lower")}
    if cycles is not None and end_cycles is not None:
        metrics["cpu_cycles"] = (end_cycles - cycles, "cycles", "lower")
    return result, metrics


def parser_case(data):
    from pytmuxlib.protocol import FEED_SLICE

    chunks = [data[i:i + FEED_SLICE] for i in range(0, len(data), FEED_SLICE)]

    async def sample():
        pane = new_pane()

        async def feed():
            for chunk in chunks:
                await resolved(pane.feed(chunk))

        _, metrics = await timed(feed)
        ms = metrics["wall_ms"][0]
        return {"throughput": (len(data) / ms / 1000, "MB/s", "higher"),
                **metrics}

    return sample


def attached_server(session):
    from pytmuxlib import ipc
    from pytmuxlib.model import ClientConn
    from pytmuxlib.server import Server

    class Sink:
        def __init__(self):
            self.bytes = 0

        def write(self, data):
            self.bytes += len(data)

        async def drain(self):
            pass

    server = Server(str(Path(ipc.default_state_dir()) / "srvperf-unused"))
    client = ClientConn(Sink())
    client.cols, client.rows = COLS, ROWS
    client.session = session
    server.sessions[session.name] = session
    server.clients.append(client)
    return server, client


def pane_tree(panes, depth=0):
    from pytmuxlib.model import Split

    if len(panes) == 1:
        return panes[0]
    middle = len(panes) // 2
    left, right = pane_tree(panes[:middle], depth + 1), pane_tree(panes[middle:], depth + 1)
    split = Split("lr" if depth % 2 == 0 else "tb", left, right)
    left.parent = right.parent = split
    return split


async def flush_sample(count, front, frames):
    from pytmuxlib import serverio
    from pytmuxlib.model import Session, Tab, Window

    panes = [new_pane(cols=CLAUDE_COLS, rows=CLAUDE_ROWS) for _ in range(count)]
    busy = Window(pane_tree(panes))
    busy.active_pane = panes[0]
    session = Session("perf", new_pane())
    session.tabs.append(Tab(1, "claude", busy))
    session.active_index = int(front)
    server, client = attached_server(session)
    client.cols, client.rows = 267, 71
    client.caps.add("claude")
    tick = server._flush_ticks

    async def wake_once(_waker, _interval):
        server.running = False
        return "tick"

    async def flush():
        server.running = True
        with patch.object(serverio._FlushWaker, "wait", wake_once):
            await resolved(tick())

    with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": os.environ["PYTMUX_HOME"]}):
        for pane in panes:
            # 실제 트랜스크립트 탐색 없이 이미 경로를 확인한 정상 틱을 잰다.
            pane._xc_resolve_n = 2
            await resolved(pane.feed(frames[0]))
        await flush()
        if any(p._claude != "busy" for p in panes):
            raise Unmeasurable("예열 화면이 Claude busy로 인식되지 않았다")
        for pane in panes:
            await resolved(pane.feed(frames[1]))
        await asyncio.sleep(0.12)   # 뒤 탭은 0.1초에 한 번만 판정한다 — 판정이 도는 틱을 잰다
        client.writer.bytes = 0
        scan_before = server._perf.scan.total
        _, metrics = await timed(flush)
        await asyncio.gather(*(getattr(server, "_bg_tasks", None) or ()))
    scanned = sum(p._scan_seq == p._feed_seq for p in panes)
    if scanned != count or any(p._claude != "busy" for p in panes):
        raise Unmeasurable(f"Claude busy 패널 {count}개 중 {scanned}개 스캔 확인")
    return {**metrics, "scan_ms": ((server._perf.scan.total - scan_before) * 1000, "ms", "lower"),
            "panes_scanned": (scanned, "panes", "count"),
            "panes_flushed": (sum(not p.dirty for p in panes), "panes", "count"),
            "sent_bytes": (client.writer.bytes, "B", "count")}


async def autorename_sample(count):
    from pytmuxlib import proc, servertree
    from pytmuxlib.model import Session, Tab, Window

    if not proc.IS_WINDOWS:
        raise Unmeasurable("이 조건의 프로세스 표는 Windows ToolHelp 스냅샷이다")
    read_table = proc._win_proc_table
    pids = range(0x10000000, 0x10000000 + count)
    tabs = [Tab(i, "shell", Window(new_pane(pid=pid))) for i, pid in enumerate(pids)]
    session = Session.restored("perf", tabs)
    server, _ = attached_server(session)
    rename = server._autorename_loop
    reads = []
    lock = threading.Lock()

    def record_table(table, start):
        ms = (time.perf_counter() - start) * 1000
        with lock:
            reads.append((ms, table is not None))
        if table is not None:
            exe_of, children = table
            # 실제 표를 읽은 뒤 서로 다른 고정 PID를 덧붙여 셸을 띄우지 않고 이름을 찾는다.
            return {**exe_of, **dict.fromkeys(pids, "pytmux-perf.exe")}, children
        return table

    def counted_table(*args, **kwargs):
        start = time.perf_counter()
        table = read_table(*args, **kwargs)
        if inspect.isawaitable(table):
            async def finish():
                return record_table(await table, start)
            return finish()
        return record_table(table, start)

    class Done(Exception):
        pass

    class Once:
        slept = False

        async def sleep(self, _seconds):
            # 한 바퀴를 다 돈 뒤 두 번째 대기에서 끊는다. 먼저 멈춘 것으로 표시하면 결과를 버린다.
            if self.slept:
                raise Done
            self.slept = True

        def __getattr__(self, name):
            return getattr(asyncio, name)

    async def once():
        try:
            await rename()
        except Done:
            pass

    with patch.object(proc, "_win_proc_table", counted_table), patch.object(servertree, "asyncio", Once()):
        server.running = True
        _, metrics = await timed(once)
        await asyncio.gather(*(getattr(server, "_bg_tasks", None) or ()))
    if any(not ok for _, ok in reads) or any(t.name != "pytmux-perf" for t in tabs):
        raise Unmeasurable("프로세스 표에서 고정 탭 이름을 확인하지 못했다")
    return {**metrics, "proc_reads": (len(reads), "calls", "lower"),
            "proc_read_ms": (sum(ms for ms, _ in reads), "ms", "lower")}


async def history_pane(lines):
    pane = new_pane(cols=80, rows=24, history_limit=lines)
    await resolved(pane.feed(wl.history_stream(lines, pane.rows)))
    check_history(pane, lines)
    return pane


def check_history(pane, lines):
    actual = len(pane._main.history.top)
    if actual != lines:
        raise Unmeasurable(f"스크롤백 {lines}행 요청, 실제 {actual}행")


def search_case(pane, lines):
    from pytmuxlib.model import Session
    from pytmuxlib.server import Server

    session = Session("perf", pane)
    server = Server.__new__(Server)

    async def sample():
        loop = asyncio.get_running_loop()
        last = time.perf_counter()
        longest = 0.0
        handle = None

        def beat():
            nonlocal last, longest, handle
            now = time.perf_counter()
            longest = max(longest, now - last)
            last = now
            handle = loop.call_soon(beat)

        handle = loop.call_soon(beat)
        try:
            result, metrics = await timed(server.search_all_panes, session, wl.SEARCH_NEEDLE)
        finally:
            handle.cancel()
            longest = max(longest, time.perf_counter() - last)
        # 찾는 줄은 이력 끝에 하나만 둬 결과 상한에 먼저 걸리지 않게 한다.
        if [item["line"] for item in result["items"]] != [lines - 1]:
            raise Unmeasurable("스크롤백 끝의 검색 결과를 확인하지 못했다")
        return {**metrics, "loop_gap_max_ms": (longest * 1000, "ms", "lower")}

    return sample


def state_case(pane, lines):
    async def sample():
        restored = new_pane(cols=pane.cols, rows=pane.rows, history_limit=lines)
        state, exported = await timed(pane.export_state)
        _, imported = await timed(restored.import_state, state)
        check_history(restored, lines)
        return {f"{stage}.{key}": value
                for stage, metrics in (("export", exported), ("import", imported))
                for key, value in metrics.items()}

    return sample


async def prepare(name, small):
    if name in PARSER_CASES:
        from pytmuxlib.protocol import FEED_SLICE

        data = wl.parser_stream(name, 128 if small else 1_000_000)
        return parser_case(data), {"bytes": len(data), "sha": wl.digest(data),
                                   "cols": COLS, "rows": ROWS, "slice": FEED_SLICE}
    if name.startswith("flush-"):
        count = 2 if small else 16
        front = name.endswith("-front")
        frames = wl.claude_update_frames(CLAUDE_COLS, CLAUDE_ROWS)
        return lambda: flush_sample(count, front, frames), {
            "panes": count, "front": front, "pane_cols": CLAUDE_COLS, "pane_rows": CLAUDE_ROWS,
            "sha": wl.digest(b"".join(frames))}
    if name == "autorename":
        count = 2 if small else 20
        return lambda: autorename_sample(count), {"tabs": count, "input": "windows-toolhelp"}
    lines = 4 if small else (10_000 if name == "state-10k" else 100_000)
    pane = await history_pane(lines)
    sample = search_case(pane, lines) if name.startswith("search-") else state_case(pane, lines)
    return sample, {"history_rows": lines, "cols": pane.cols, "rows": pane.rows}


async def measure_cases(names, *, reps, small=False):
    box = box_id()
    rep = {
        "schema": "pytmux-srvperf-cases/1", "reps": reps,
        "env": {"box": box, "reference_box": box in REFERENCE_BOXES,
                "python": platform.python_version(), "os": platform.platform()},
        "workloads": {}, "metrics": {}, "unmeasured": {},
    }
    for name in names:
        try:
            sample, params = await prepare(name, small)
            rep["workloads"][name] = params
            results = []
            for _ in range(reps):
                gc.collect()
                results.append(await asyncio.wait_for(sample(), 120))
            for key, (_, unit, better) in results[0].items():
                if any(key not in result for result in results):
                    continue
                values = [result[key][0] for result in results]
                rep["metrics"][f"{name}.{key}"] = {
                    "unit": unit, "better": better, "case": name,
                    **_summ(values, better), "samples": values,
                }
        except (AttributeError, ImportError, KeyError, OSError, TypeError, Unmeasurable) as exc:
            rep["unmeasured"][name] = f"{type(exc).__name__}: {exc or '120초 제한'}"
    return rep
