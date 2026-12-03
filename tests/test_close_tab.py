"""close-tab(pytmux-722) — 탭의 앱·셸·손자까지 끝내고 탭을 닫는다.

재는 것:
  · 서버 `close_window` 가 활성 탭의 패널마다 «트리 끝내기» 를 부르고, 다른 탭은 안 건드린다.
  · `kill_window`(kill-tab) 는 종전대로 트리 끝내기를 부르지 **않는다**(대조군).
  · 닫기 작업(`begin_pty_close(tree=True)`)이 terminate 대신 kill_tree 를 부른다.
  · pty-host 의 `signal how=tree` 가 그 패널을 tree 로 닫는다.
  · 원격 탭에서는 서버가 거부한다(§1.7-c 목록).
  · 정본 클라 `close-tab` 이 `close_window` 를 보낸다.
  · Windows 실측: 실제 ConPTY 셸이 띄운 «분리된 손자»(DETACHED_PROCESS)까지 끝난다 —
    종전 길(셸 terminate + 의사 콘솔 닫기)은 그 손자를 남긴다(대조군 · 같은 시험 안).
"""
import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

from harness import patched, wait_for
from run import skip
from pytmuxlib import pty_backend, ptyhost, serverremote
from pytmuxlib.model import Pane, Session, Tab, Window
from pytmuxlib.server import Server


class _FakePty(pty_backend.PtyProcess):
    def __init__(self):
        self.pid = 4242
        self.calls = []
        self.closed = False

    def start_reader(self, loop, on_data, on_eof):
        pass

    def stop_reader(self):
        self.calls.append("stop_reader")

    def write(self, data):
        pass

    def set_winsize(self, rows, cols):
        pass

    def terminate(self):
        self.calls.append("terminate")

    def kill(self):
        self.calls.append("kill")

    def kill_tree(self):
        self.calls.append("kill_tree")
        return True

    def close(self):
        self.closed = True
        self.calls.append("close")

    def reap(self, *, block=False):
        return 0 if self.closed else None


def _server():
    srv = Server.__new__(Server)
    srv.loop = asyncio.get_running_loop()
    srv.running = True
    srv._pty_host = None
    srv._session_seq = 0
    srv.sessions = {}
    srv.clients = []
    srv.exit_empty = False
    srv.plugins = SimpleNamespace(pane_closing=lambda *_: None)
    return srv


def _pane():
    pty = _FakePty()
    pane = Pane(pty.pid, -1, 80, 24)
    pane.pty = pty
    return pane


def _two_tabs(srv):
    """탭 0 = 패널 하나(대조) · 탭 1 = 패널 하나(활성 · 닫을 탭)."""
    keep = _pane()
    sess = Session("t722", keep)
    target = _pane()
    sess.tabs.append(Tab(1, "app", Window(target)))
    sess.active_index = 1
    srv.sessions[sess.name] = sess
    return sess, keep, target


async def _settle(srv, pty):
    await wait_for(lambda: pty.closed, step=0.01)
    closes = getattr(srv, "_pty_closes", set())
    await wait_for(lambda: not closes, step=0.01)


async def test_close_window_kills_tree_of_active_tab_only():
    srv = _server()
    sess, keep, target = _two_tabs(srv)
    target_pty = target.pty
    srv.close_window(sess)
    await _settle(srv, target_pty)
    assert "kill_tree" in target_pty.calls, target_pty.calls
    assert keep.pty.calls == [], keep.pty.calls
    assert [t.window.root for t in sess.tabs] == [keep]


async def test_kill_window_does_not_kill_tree():
    # 대조군 — kill-tab 은 종전 거동(셸만)이다. 이것이 녹색이고 위가 적색이면
    # close_window 가 tree 를 안 넘긴 것이다.
    srv = _server()
    sess, keep, target = _two_tabs(srv)
    target_pty = target.pty
    srv.kill_window(sess)
    await _settle(srv, target_pty)
    assert "kill_tree" not in target_pty.calls, target_pty.calls
    assert "terminate" in target_pty.calls


def test_begin_pty_close_tree_calls_kill_tree_not_terminate():
    pty = _FakePty()
    pty_backend.begin_pty_close(pty, terminate=True, tree=True).result(5)
    assert pty.calls[0] == "kill_tree", pty.calls
    assert "terminate" not in pty.calls
    plain = _FakePty()
    pty_backend.begin_pty_close(plain, terminate=True).result(5)
    assert "kill_tree" not in plain.calls and plain.calls[0] == "terminate"


def test_ptyhost_signal_tree_closes_pane_with_tree():
    host = ptyhost.PtyHost.__new__(ptyhost.PtyHost)
    seen = []
    host.panes = {7: SimpleNamespace(pty=object())}
    host._close_pty = lambda pty, *, reaped, tree=False: seen.append((reaped, tree))
    host._signal(7, "tree")
    assert seen == [(False, True)] and 7 not in host.panes
    # 종전 how 는 그대로 terminate 로 간다(트리 아님).
    calls = []
    host.panes = {8: SimpleNamespace(pty=SimpleNamespace(
        terminate=lambda: calls.append("t"), kill=lambda: calls.append("k")))}
    host._signal(8, "terminate")
    assert calls == ["t"] and 8 in host.panes


def test_close_window_refused_on_remote_tab():
    assert "close_window" in serverremote._REMOTE_BLOCK_ACTIONS


def test_canonical_client_close_tab_sends_close_window():
    from pytmuxlib import clientcmd
    sent = []
    fake = SimpleNamespace(
        aliases={}, plugins=SimpleNamespace(handle_command=lambda *_: False),
        send_cmd=lambda action, **kw: sent.append((action, kw)),
        # 원격 탭을 보는 중이어도 remote_detach 로 갈음하지 않는다(서버가 거부한다).
        _active_remote_host=lambda: "far", _active_tab_index=lambda: 3)
    clientcmd._CommandMixin._run_command(fake, "close-tab")
    assert sent == [("close_window", {})], sent
    sent.clear()
    clientcmd._CommandMixin._run_command(fake, "kill-tab")     # 대조군 — 종전 라우팅
    assert sent == [("remote_detach", {"host": "far", "index": 3})], sent


_CHILD = r'''
import os, subprocess, sys, time
DETACHED = 0x00000008; NEWGRP = 0x00000200
g1 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
g2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                      creationflags=DETACHED | NEWGRP)
with open(sys.argv[1] + ".tmp", "w") as f:
    f.write("%d %d %d\n" % (os.getpid(), g1.pid, g2.pid))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(120)
'''


def _windows_tree(old_path: bool):
    """실 ConPTY 셸 → 앱 → (붙은 손자 · 분리된 손자). 핸들을 미리 열어 PID 재사용과
    무관하게 «내가 띄운 그 프로세스» 만 잰다. 남은 것은 그 핸들로만 정리한다."""
    import ctypes
    from ctypes import wintypes
    from pytmuxlib import conpty
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    tmp = tempfile.mkdtemp(prefix="pytmux-722-")
    child, pidfile = os.path.join(tmp, "child.py"), os.path.join(tmp, "pids")
    with open(child, "w", encoding="utf-8") as f:
        f.write(_CHILD)
    cp = conpty._ConPty(80, 24)
    threading.Thread(target=lambda: [None for _ in iter(cp.read, b"")],
                     daemon=True).start()
    shell = cp.spawn(["cmd.exe", "/k", subprocess.list2cmdline(
        [sys.executable, child, pidfile])])
    handles = []
    try:
        assert cp.has_job(), "패널 Job 을 못 만들었다"
        deadline = time.monotonic() + 120
        while not os.path.exists(pidfile):
            assert time.monotonic() < deadline, "앱이 손자 pid 를 안 적었다"
            time.sleep(0.05)
        pids = [shell] + [int(x) for x in open(pidfile).read().split()]
        handles = [k32.OpenProcess(0x00100000 | 0x0001, False, p) for p in pids]
        assert all(handles), "띄운 프로세스 핸들을 못 열었다"
        if old_path:
            cp.terminate()
            cp.close()
        else:
            assert cp.kill_tree() is True
        alive = []
        for p, h in zip(pids, handles):
            if k32.WaitForSingleObject(h, 3000) != 0:
                alive.append(p)
        return pids, alive
    finally:
        for h in handles:
            if h:
                if k32.WaitForSingleObject(h, 0) != 0:
                    k32.TerminateProcess(h, 1)      # 내가 띄운 것 · 그 핸들로만
                k32.CloseHandle(h)
        cp.close()


def test_windows_real_conpty_kill_tree_ends_detached_grandchild():
    if os.name != "nt":
        skip("Windows ConPTY 전용(패널 Job)")
        return
    pids, alive = _windows_tree(old_path=False)
    assert alive == [], "close-tab 뒤 남은 pid %s (셸·앱·손자 %s)" % (alive, pids)
    # 대조군: 종전 길은 분리된 손자(마지막 pid)를 남긴다 — 시험이 무는지 확인.
    pids, alive = _windows_tree(old_path=True)
    assert alive == [pids[-1]], "대조군이 기대와 다르다: 남은 %s / %s" % (alive, pids)
