"""pytmux-727 갈래 2 — 셸이 **스스로 끝난 직후**(서버가 그 exit 를 처리하기 전) 온 close-tab.

Windows 실기(2026-12-08 · pty-host 모드)에서 재현된 결함: host 가 `exit` 를 보내고 패널을
`panes` 에서 뺀 직후 `signal how=tree` 가 오면 `had=False` → `tree_closed ok=None` → 서버는
None 을 알림 없이 넘겼다. 탭은 사라지고 DETACHED 손자는 남고 알림도 없다(조용한 강등).

고친 약속(«조용한 강등 0»):
  · 자연 해체는 패널 Job 핸들을 유예(`REAPED_TREE_GRACE`) 동안 남긴다 → 늦은 tree 가 그 Job
    으로 손자까지 끝낸다(ok=True).
  · 끝낼 길이 없으면(Job 없음 · 유예 지남 · POSIX · pywinpty) ok=False → 서버 알림.
  · 옛(727 시기) host 가 ok=None 으로 답해도, 서버가 그 패널의 exit 를 먼저 봤으면 False 로 읽는다.

경합을 타이밍에 기대지 않는다 — «host 가 exit 를 보낸 뒤 · 서버가 처리하기 전» 상태를 만들어
놓고 tree 를 주입한다.
"""
import asyncio
import concurrent.futures
import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time

from harness import patched, wait_for
from run import skip
from pytmuxlib import pty_backend, ptyhost, ptyhostclient
from pytmuxlib import ptyhostproto as proto
from pytmuxlib.ptyhostclient import PtyHostClient


# ── _OwnedConPty 상태 기계(전 OS · 가짜 conpty) ──────────────────────────────────

class _FakeCp:
    """`conpty._ConPty` 대역 — Job 핸들 남기기(keep_job)·놓기(release_job)를 흉내낸다."""

    def __init__(self, job=True):
        self.pid = 1
        self.job = job
        self.calls = []

    def has_job(self):
        return self.job

    def kill_tree(self, timeout=2.0):
        self.calls.append("kill_tree")
        return True if self.job else False

    def terminate(self):
        self.calls.append("terminate")

    def read(self, n=0):
        return b""                 # 리더 스레드가 곧장 EOF 로 빠진다

    def release_job(self):
        self.calls.append("release_job")
        self.job = False

    def close_with_reader(self, join_io=None, keep_job=False):
        self.calls.append(("close_with_reader", keep_job))
        if not keep_job:
            self.job = False          # 종전: 해체가 Job 핸들까지 닫는다
        if join_io:
            join_io()


def _owned(cp):
    o = pty_backend._OwnedConPty.__new__(pty_backend._OwnedConPty)
    o._close_lock = threading.Lock()
    o._close_done = None
    o._close_tree = False
    o._cp = cp
    o._stop = threading.Event()
    o._resume_evt = threading.Event()
    o._exit = None
    o._reader = o._watcher = None
    o._loop = None
    o.tree_result = None
    return o


def test_natural_close_keeps_job_so_late_tree_kills_tree():
    """자연 해체가 **다 끝난 뒤**(`_cp` 없음) 온 tree 도 남겨 둔 Job 으로 끝낸다."""
    cp = _FakeCp()
    o = _owned(cp)
    o.begin_close(natural=True).result(5)
    assert o._cp is None
    assert ("close_with_reader", True) in cp.calls, cp.calls
    assert o.tree_capable() is True                   # 서버 판정(인프로세스)도 «tree 가능»
    o.begin_close(terminate=True, tree=True).result(5)
    assert cp.calls.count("kill_tree") == 1, cp.calls
    assert o.tree_result is True
    assert "release_job" in cp.calls                  # 끝냈으면 쥐지 않는다
    assert o.tree_capable() is False


def test_explicit_close_does_not_keep_job():
    """대조군 — 명시적 닫기(kill-tab · host close)는 종전대로 Job 까지 닫는다."""
    cp = _FakeCp()
    o = _owned(cp)
    o.begin_close(terminate=True).result(5)
    assert ("close_with_reader", False) in cp.calls, cp.calls
    assert o.tree_capable() is False


def test_late_tree_without_job_answers_false_not_none():
    """끝낼 Job 이 없으면 결과는 None(«확인 못 함» → 알림 없음)이 아니라 False."""
    o = _owned(_FakeCp(job=False))
    o.begin_close(natural=True).result(5)
    o.begin_close(tree=True).result(5)
    assert o.tree_result is False
    # 이미 해체가 끝나 의사 콘솔도 남긴 것도 없는 경우
    o2 = _owned(None)
    o2.begin_close(natural=True).result(5)
    o2.begin_close(tree=True).result(5)
    assert o2.tree_result is False


def test_kept_job_is_released_after_grace():
    cp = _FakeCp()
    o = _owned(cp)
    with patched(pty_backend, REAPED_TREE_GRACE=0.05):
        o.begin_close(natural=True).result(5)
    assert o.tree_capable() is True
    deadline = time.monotonic() + 5
    while o.tree_capable() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert o.tree_capable() is False
    assert cp.calls.count("release_job") == 1, cp.calls


# ── host: exit 를 보낸 뒤 온 signal tree (전 OS · 가짜 pty) ────────────────────────

class _Buf:
    def __init__(self):
        self.frames = []

    def write(self, raw):
        self.frames.append(raw)

    def jsons(self, op):
        out = []
        for raw in self.frames:
            # 'J' 프레임 = 4바이트 길이 + 'J' + JSON (ptyhostproto.encode_json)
            if raw[4:5] != proto.TYPE_JSON:
                continue
            msg = json.loads(raw[5:].decode("utf-8"))
            if msg.get("op") == op:
                out.append(msg)
        return out


class _ReapedPty(pty_backend.PtyProcess):
    pid = 4242

    def __init__(self, capable=True):
        self.capable = capable
        self.calls = []
        self.tree_result = None

    def reap(self, *, block=False):
        return 0

    def tree_capable(self):
        return self.capable

    def kill_tree(self):
        self.calls.append("kill_tree")
        return None

    def release_kept_job(self):
        self.calls.append("release_kept_job")

    def stop_reader(self):
        pass

    def close(self):
        pass


def _host_with_pane(pty):
    host = ptyhost.PtyHost(asyncio.get_running_loop())
    host._writer = _Buf()
    host.panes[1] = ptyhost._PaneEntry(1, pty, 80, 24, pty.pid)
    return host


def _fake_begin(seen, result=True):
    def begin(pty, **kw):
        seen.append(kw)
        pty.tree_result = result
        f = concurrent.futures.Future()
        f.set_result(None)
        return f
    return begin


async def _natural_exit_then_tree(pty, *, windows=True, result=True, before_tree=None):
    seen = []
    with patched(pty_backend, IS_WINDOWS=windows,
                 begin_pty_close=_fake_begin(seen, result)):
        host = _host_with_pane(pty)
        await host._finish_eof(1)                  # host: exit 송신 + 패널 은퇴
        assert host._writer.jsons("exit"), "exit 를 안 보냈다"
        assert 1 not in host.panes
        seen.clear()                               # 자연 은퇴의 닫기는 세지 않는다
        if before_tree is not None:
            before_tree(host)
        host._signal(1, "tree")                    # 서버: exit 를 처리하기 전에 정한 close-tab
        await wait_for(lambda: host._writer.jsons("tree_closed"), timeout=3.0, step=0.01)
    return host, seen, host._writer.jsons("tree_closed")


async def test_host_tree_after_natural_exit_is_enforced():
    pty = _ReapedPty(capable=True)
    host, seen, acks = await _natural_exit_then_tree(pty)
    assert seen == [{"reap": False, "tree": True}], seen
    assert acks == [{"op": "tree_closed", "pane": 1, "ok": True}], acks


async def test_host_tree_after_natural_exit_unconfirmed_is_false():
    """tree 를 걸었지만 Job 이 안 비었다(또는 결과를 모른다) → False(알림)."""
    for res in (False, None):
        pty = _ReapedPty(capable=True)
        host, seen, acks = await _natural_exit_then_tree(pty, result=res)
        assert acks == [{"op": "tree_closed", "pane": 1, "ok": False}], (res, acks)


async def test_host_tree_after_natural_exit_without_tree_support_is_false():
    """Job 없음/pywinpty → ok=False. ⛔ 거둔 pty 에 kill_tree 를 부르지 않는다."""
    pty = _ReapedPty(capable=False)
    host, seen, acks = await _natural_exit_then_tree(pty)
    assert seen == [] and "kill_tree" not in pty.calls
    assert acks == [{"op": "tree_closed", "pane": 1, "ok": False}], acks


async def test_host_posix_reaped_pane_is_false_without_signalling():
    """POSIX: 거둔 pid 의 그룹에 시그널을 쏘지 않는다(PID 재사용) — 그냥 False."""
    pty = _ReapedPty(capable=True)
    host, seen, acks = await _natural_exit_then_tree(pty, windows=False)
    assert seen == [] and "kill_tree" not in pty.calls
    assert acks == [{"op": "tree_closed", "pane": 1, "ok": False}], acks


async def test_host_unknown_pane_still_answers_none():
    """대조군(갈래 4 재전송): 이 host 가 모르는 패널은 종전대로 None — 집합만 비운다."""
    host = _host_with_pane(_ReapedPty())
    host._signal(9, "tree")
    assert host._writer.jsons("tree_closed") == [
        {"op": "tree_closed", "pane": 9, "ok": None}]


async def test_host_forgets_reaped_pane_once_server_retires_it():
    """서버가 그 exit 를 처리해 `close` 를 보냈으면(은퇴) 남긴 것을 놓는다 — 그 뒤 tree 는 None."""
    pty = _ReapedPty(capable=True)
    host = _host_with_pane(pty)
    with patched(pty_backend, IS_WINDOWS=True, begin_pty_close=_fake_begin([])):
        await host._finish_eof(1)
        await host._on_control({"op": "close", "pane": 1}, host._writer)
        assert "release_kept_job" in pty.calls
        host._signal(1, "tree")
    assert host._writer.jsons("tree_closed") == [
        {"op": "tree_closed", "pane": 1, "ok": None}]


async def test_host_reaped_pane_expires_after_grace():
    pty = _ReapedPty(capable=True)
    with patched(pty_backend, REAPED_TREE_GRACE=0.0):
        host, seen, acks = await _natural_exit_then_tree(pty)
    assert seen == [] and acks == [{"op": "tree_closed", "pane": 1, "ok": None}], acks


# ── 서버 쪽 프록시: 옛(727 시기) host 가 None 으로 답해도 exit 를 먼저 봤으면 False ──────

def _client():
    c = PtyHostClient.__new__(PtyHostClient)
    PtyHostClient.__init__(c, loop=asyncio.new_event_loop())
    c._endpoint = "test-727-reaped"
    return c


def test_client_reads_none_after_exit_as_shell_only():
    got = []
    c = _client()
    try:
        c.on_tree_closed = lambda pane, ok: got.append((pane, ok))
        c.register(4, lambda d: None, lambda: None)
        c.tree_requested(4)                                    # close-tab 이 먼저 나갔고
        c._dispatch_json({"op": "exit", "pane": 4, "status": 0})   # 엇갈린 exit 가 왔다
        c._dispatch_json({"op": "tree_closed", "pane": 4, "ok": None})
        assert got == [(4, False)], got
        # exit 를 받은 뒤(서버가 은퇴시키기 전)에 close-tab 이 나간 순서도 같다.
        got.clear()
        c.register(5, lambda d: None, lambda: None)
        c._dispatch_json({"op": "exit", "pane": 5, "status": 0})
        c.tree_requested(5)
        c._dispatch_json({"op": "tree_closed", "pane": 5, "ok": None})
        assert got == [(5, False)], got
        # 대조군: exit 없이 None(이미 없는 패널 · 재전송) 은 그대로 None, bool 은 그대로.
        got.clear()
        c.register(6, lambda d: None, lambda: None)
        c.tree_requested(6)
        c._dispatch_json({"op": "tree_closed", "pane": 6, "ok": None})
        c.register(7, lambda d: None, lambda: None)
        c.tree_requested(7)
        c._dispatch_json({"op": "exit", "pane": 7, "status": 0})
        c._dispatch_json({"op": "tree_closed", "pane": 7, "ok": True})
        assert got == [(6, None), (7, True)], got
    finally:
        ptyhostclient._UNCONFIRMED_TREE.pop(c._endpoint, None)
        c.loop.close()


# ── Windows 실측: 진짜 host(인프로세스) · 진짜 ConPTY · 분리된 손자 ────────────────────

_SHELL = r'''
import os, subprocess, sys
DETACHED = 0x00000008; NEWGRP = 0x00000200
g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                     creationflags=DETACHED | NEWGRP)
with open(sys.argv[1] + ".tmp", "w") as f:
    f.write("%d %d\n" % (os.getpid(), g.pid))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
'''   # 손자를 남기고 «셸» 은 스스로 끝난다


async def _real_reaped_tree(simulate_old_host: bool):
    """«host 가 exit 를 보냈고 서버는 아직 처리 전» 상태에서 tree 를 보낸다.
    돌려주는 값 = (tree_closed 의 ok, 손자가 3초 안에 끝났나)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    tmp = tempfile.mkdtemp(prefix="pytmux-727r-")
    script, pidfile = os.path.join(tmp, "shell.py"), os.path.join(tmp, "pids")
    portfile = os.path.join(tmp, "host.port")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_SHELL)
    host = ptyhost.PtyHost()
    task = asyncio.ensure_future(host.serve("tcp:127.0.0.1:0", portfile=portfile))
    client = PtyHostClient()
    h = None
    try:
        assert await wait_for(lambda: os.path.exists(portfile), timeout=10.0, step=0.02)
        port = int(open(portfile, encoding="utf-8").read().strip())
        await client.connect(f"tcp:127.0.0.1:{port}")
        assert await wait_for(lambda: "tree" in client.host_caps, timeout=5.0, step=0.02)
        got = []
        client.on_tree_closed = lambda pane, ok: got.append((pane, ok))
        client.register(1, lambda d: None, lambda: None)
        client.spawn(1, [sys.executable, script, pidfile], 80, 24)
        assert await wait_for(lambda: os.path.exists(pidfile), timeout=60.0, step=0.05), \
            "셸이 손자 pid 를 안 적었다"
        grand = int(open(pidfile).read().split()[1])
        h = k32.OpenProcess(0x00100000 | 0x0001, False, grand)   # SYNCHRONIZE|TERMINATE
        assert h, "손자 핸들을 못 열었다"
        # host 가 셸의 자연 종료를 거두고 exit 를 보낼 때까지 — 서버는 이것을 «아직 처리 전».
        assert await wait_for(lambda: client.exit_status(1) is not None or
                              1 not in client._alive, timeout=15.0, step=0.02), "exit 미수신"
        assert 1 not in host.panes
        assert k32.WaitForSingleObject(h, 0) != 0, "손자가 벌써 끝났다(시험 전제 깨짐)"
        if simulate_old_host:
            host._reaped.clear()       # 종전 host: 거둔 패널을 잊는다 → ok=None
        client.tree_requested(1)
        assert await wait_for(lambda: got, timeout=10.0, step=0.02), "tree_closed 미수신"
        assert got[0][0] == 1
        ended = k32.WaitForSingleObject(h, 3000) == 0
        return got[0][1], ended
    finally:
        if h:
            if k32.WaitForSingleObject(h, 0) != 0:
                k32.TerminateProcess(h, 1)        # 내가 띄운 손자 · 그 핸들로만
            k32.CloseHandle(h)
        with contextlib.suppress(Exception):
            await client.close()
        if host._server is not None:
            host._server.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        for pid in list(host.panes):
            host._close_pane(pid)
        for pid in list(host._reaped):
            host._forget_reaped(pid)
        with contextlib.suppress(Exception):
            await pty_backend.settle_pty_closes(host.loop, host._closes)
        ptyhostclient._UNCONFIRMED_TREE.pop(client._endpoint, None)
        shutil.rmtree(tmp, ignore_errors=True)


async def test_windows_real_host_tree_after_natural_exit_ends_detached_grandchild():
    if os.name != "nt":
        skip("Windows ConPTY 전용(패널 Job)")
        return
    ok, ended = await _real_reaped_tree(simulate_old_host=False)
    assert (ok, ended) == (True, True), (ok, ended)
    # 대조군: 거둔 패널을 잊는 host(종전 동작)는 손자를 남긴다 — 그래도 서버는 그 None 을
    # «셸만 끝났다»(False)로 읽어 알림을 낸다(조용한 강등 0).
    ok, ended = await _real_reaped_tree(simulate_old_host=True)
    assert (ok, ended) == (False, False), (ok, ended)
