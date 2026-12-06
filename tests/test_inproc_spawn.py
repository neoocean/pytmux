"""Windows 인프로세스 PTY 생성 중의 입력, 순서, 패널 수명(pytmux-718)."""
import asyncio
import base64
from contextlib import asynccontextmanager
import io
import threading
from types import SimpleNamespace

from harness import patched, wait_for
from pytmuxlib import pty_backend, serverpersist
from pytmuxlib.model import Pane, Session
from pytmuxlib.server import Server
from pytmuxlib.serverio import ServerIOMixin


class _FakePty(pty_backend.PtyProcess):
    def __init__(self):
        self.pid = 5151
        self.log = []
        self.reader = False
        self.terminated = False
        self.closed = False

    def start_reader(self, loop, on_data, on_eof):
        self.reader = True

    def stop_reader(self):
        self.reader = False

    def write(self, data):
        self.log.append(("write", data))

    def set_winsize(self, rows, cols):
        self.log.append(("resize", rows, cols))

    def terminate(self):
        self.terminated = True

    def close(self):
        self.closed = True

    def reap(self, *, block=False):
        return 0 if self.closed else None


def _server():
    # 소켓과 플러그인 초기화 없이 실제 서버의 패널/입력 메서드를 호출한다.
    srv = Server.__new__(Server)
    srv.loop = asyncio.get_running_loop()
    srv.running = True
    srv._pty_host = None
    srv._session_seq = 0
    srv.sessions = {}
    srv.clients = []
    srv.exit_empty = False
    srv.errors = []
    srv.plugins = SimpleNamespace(
        pane_osc=None,
        pane_closing=lambda *_: None,
        server_input_filter=lambda _srv, _pane, data: data,
        server_input=lambda *_: None,
        shell_launch=lambda _srv, argv, _env: argv,   # pytmux-791 훅(주입 없음)
    )
    return srv


def _input(srv, sess, pane, data):
    srv._handle_input(SimpleNamespace(session=sess),
                      {"pane": pane.id, "data": base64.b64encode(data)})


@asynccontextmanager
async def _blocked_spawn(*, fail=False):
    srv = _server()
    started = threading.Event()
    gate = threading.Event()
    pty = _FakePty()

    def spawn(*args, **kwargs):
        started.set()
        assert gate.wait(1 if threading.current_thread() is threading.main_thread()
                         else 10), "ConPTY spawn blocked the server loop"
        if fail:
            raise OSError("fake ConPTY failure")
        return pty

    def shell_argv_env(*args, **kwargs):
        assert asyncio.get_running_loop() is srv.loop
        return ["fake-shell"], {}

    with patched(pty_backend, IS_WINDOWS=True, spawn=spawn), patched(
            srv, _shell_argv_env=shell_argv_env,
            _log_error=lambda *args, **kw: srv.errors.append((args, kw)),
            _broadcast_session=lambda *_: None):
        try:
            yield srv, started, gate, pty
        finally:
            gate.set()
            await wait_for(lambda: not srv._bg_tasks, step=0.01)


def _existing_session(srv):
    pty = _FakePty()
    pane = Pane(pty.pid, -1, 80, 24)
    pane.pty = pty
    sess = Session("test", pane)
    srv.sessions[sess.name] = sess
    return sess, pane


async def test_a_spawn_does_not_hold_up_other_panes_input():
    async with _blocked_spawn() as (srv, started, gate, pty):
        sess, old = _existing_session(srv)
        srv.split_pane(sess, "lr", path="home")
        await wait_for(started.is_set, step=0.01)
        _input(srv, sess, old, b"hi")
        assert old.pty.log == [("write", b"hi")]
        assert not srv.errors, "ConPTY spawn blocked the server loop"
        pane = sess.active_window.active_pane
        assert pane is not old and pane.child_pid == pane.pty.pid == -1
        assert srv._pane_cwd(pane) is None
        assert not gate.is_set() and not pty.reader
        gate.set()
        await wait_for(lambda: pane.pty is pty, step=0.01)
        assert pane.child_pid == pty.pid and pty.reader


async def test_input_and_resize_replay_in_order():
    async with _blocked_spawn() as (srv, started, gate, pty):
        # serve()의 prewarm과 첫 attach가 사용하는 기본 세션 진입점.
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        _input(srv, sess, pane, b"A")
        pane.resize(90, 30)
        await wait_for(started.is_set, step=0.01)
        _input(srv, sess, pane, b"B")
        pane.resize(100, 40)
        assert not pty.log
        gate.set()
        await wait_for(lambda: pane.pty is pty, step=0.01)
        assert pty.log == [
            ("write", b"A"), ("resize", 30, 90),
            ("write", b"B"), ("resize", 40, 100),
        ]


async def test_queue_overflow_drops_oldest_and_logs_once():
    async with _blocked_spawn() as (srv, started, gate, pty):
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        with patched(pty_backend.PendingPty, _QUEUE_LIMIT=200):
            pane.pty.write(b"A")
            pane.resize(90, 30)
            pane.pty.write(b"B")
            pane.resize(100, 40)
            pane.pty.write(b"C")
        gate.set()
        await wait_for(lambda: pane.pty is pty, step=0.01)
        assert pty.log == [("write", b"B"), ("resize", 40, 100), ("write", b"C")]
        assert len(srv.errors) == 1
        assert "queue overflow" in srv.errors[0][0][1]


async def test_close_during_spawn_discards_input_and_closes_late_pty():
    async with _blocked_spawn() as (srv, started, gate, pty):
        sess, old = _existing_session(srv)
        srv.split_pane(sess, "lr", path="home")
        pane = sess.active_window.active_pane
        await wait_for(started.is_set, step=0.01)
        _input(srv, sess, pane, b"discard")
        srv.kill_pane(sess, pane)
        assert sess.active_window.panes() == [old]
        gate.set()
        await wait_for(lambda: not srv._bg_tasks, step=0.01)
        assert pty.closed and pty.terminated and not pty.reader
        assert not pty.log and sess.active_window.panes() == [old]


async def test_last_window_close_cancels_pending_popup():
    async with _blocked_spawn() as (srv, started, gate, pty):
        sess, _ = _existing_session(srv)
        srv.popup_open(sess, "fake command", cwd="where")
        await wait_for(started.is_set, step=0.01)
        srv.kill_window(sess)
        assert sess.popup is None and not srv.sessions
        gate.set()
        await wait_for(lambda: not srv._bg_tasks, step=0.01)
        assert pty.closed and pty.terminated and not pty.reader


async def test_spawn_failure_only_removes_that_pane():
    async with _blocked_spawn(fail=True) as (srv, started, gate, pty):
        sess, old = _existing_session(srv)
        srv.split_pane(sess, "lr", path="home")
        pane = sess.active_window.active_pane
        await wait_for(started.is_set, step=0.01)
        gate.set()
        await wait_for(lambda: not srv._bg_tasks, step=0.01)
        assert sess.active_window.panes() == [old] and not old.pty.closed
        assert srv.errors == [(("spawn_pane", f"pane {pane.id}"), {})]
        _input(srv, sess, old, b"still here")
        assert old.pty.log == [("write", b"still here")]


async def test_failed_prewarm_keeps_server_listening_for_the_next_attach():
    async with _blocked_spawn(fail=True) as (srv, started, gate, _):
        srv.exit_empty = True
        srv.ensure_default_session(80, 24)
        await wait_for(started.is_set, step=0.01)
        gate.set()
        await wait_for(lambda: not srv._bg_tasks, step=0.01)
        assert srv.running and not srv.sessions
        pty = _FakePty()
        with patched(pty_backend, spawn=lambda *a, **kw: pty):
            sess = srv.get_or_create_session(None, 80, 24)
            await wait_for(lambda: sess.active_window.active_pane.pty is pty, step=0.01)


async def test_respawn_discards_old_queue_and_serializes_creation():
    async with _blocked_spawn() as (srv, started, gate, old_pty):
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        await wait_for(started.is_set, step=0.01)
        _input(srv, sess, pane, b"old")
        new_pty = _FakePty()
        new_started = threading.Event()

        def spawn(*args, **kwargs):
            new_started.set()
            assert old_pty.closed
            return new_pty

        with patched(pty_backend, spawn=spawn):
            srv.respawn_pane(sess)
            _input(srv, sess, pane, b"new")
            # 부정 단언 — 잠금이 옛 생성을 쥔 동안 새 생성은 시작하지 않는다.
            assert not await wait_for(new_started.is_set, timeout=0.05, step=0.01)
            gate.set()
            await wait_for(lambda: pane.pty is new_pty, step=0.01)
        assert old_pty.closed and not old_pty.log and not old_pty.reader
        assert new_pty.log == [("write", b"new")]


async def test_shutdown_closes_pending_popup_even_if_completion_is_cancelled():
    async with _blocked_spawn() as (srv, started, gate, pty):
        sess, _ = _existing_session(srv)
        srv.popup_open(sess, "fake command", cwd="where")
        pending = sess.popup["pane"].pty
        await wait_for(started.is_set, step=0.01)
        # 실제 shutdown의 loop.stop 대신, 완료 태스크가 먼저 취소되는 경우를 재현한다.
        with patched(ServerIOMixin, shutdown=lambda self: setattr(self, "running", False)):
            srv.shutdown()
        assert pending.closed
        for task in list(srv._bg_tasks):
            task.cancel()
        await wait_for(lambda: not srv._bg_tasks, step=0.01)
        gate.set()
        await wait_for(lambda: pty.closed, step=0.01)
        assert pty.terminated and not pty.reader


async def test_restored_first_pane_accepts_input_before_pty_exists():
    async with _blocked_spawn() as (srv, started, gate, pty):
        layout = '{"sessions":[{"name":"saved","windows":[{"root":{"type":"pane"}}]}]}'
        with patched(serverpersist, open=lambda *a, **k: io.StringIO(layout)):
            assert srv.restore_layout("saved-layout.json")
        sess = srv.sessions["saved"]
        pane = sess.active_window.active_pane
        assert pane.child_pid == -1
        _input(srv, sess, pane, b"restored")
        gate.set()
        await wait_for(lambda: pane.pty is pty, step=0.01)
        assert pty.log == [("write", b"restored")]


async def test_non_windows_still_spawns_synchronously():
    srv = _server()
    pty = _FakePty()
    with patched(pty_backend, IS_WINDOWS=False, spawn=lambda *a, **kw: pty), patched(
            srv, _panel_env=lambda *_: {"SHELL": "/bin/sh"}):
        pane = srv.spawn_pane(80, 24)
    assert pane.pty is pty and pane.child_pid == pty.pid and pty.reader
    assert srv._bg_tasks is None
