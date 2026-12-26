"""pipe-pane 생성과 해제 사이의 순서를 느린 Popen의 진입·반환 경계에서 고정한다."""
import asyncio
import io
import subprocess
import sys
import threading
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock, patch

import harness  # noqa: F401
from pytmuxlib import proc, server
from pytmuxlib.model import ClientConn, Pane, Session
from pytmuxlib.pipesink import PipeSink


class _Input(io.BytesIO):
    def close(self):
        self.received = self.getvalue()
        super().close()


class _Child:
    def __init__(self):
        self.stdin = _Input()
        self.stopped = False

    def terminate(self):
        self.stopped = True

    kill = terminate

    def wait(self):
        assert self.stopped
        return 0


class _Launch:
    def __init__(self):
        self.loop_thread = threading.get_ident()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.children = []
        self.commands = []

    def __call__(self, argv, **kwargs):
        assert threading.get_ident() != self.loop_thread, "Popen이 루프에서 실행됐다"
        # Windows 의 argv 는 리스트가 아니라 명령 줄 문자열이다(pytmux-1072) — 모양을 풀지 않고
        # 제품이 그 명령으로 만들었을 값과 맞댄다.
        self.commands.append(next(c for c in ("one", "two", "obsolete", "too late")
                                  if argv == proc.shell_argv(c)))
        self.entered.set()
        assert self.release.wait(10)
        child = _Child()
        self.children.append(child)
        return child


@contextmanager
def _setup():
    srv = server.Server.__new__(server.Server)
    pane = Pane(-1, -1, 32, 4)
    sess = Session("test", pane)
    srv.sessions = {sess.name: sess}
    srv._log_error = Mock()
    srv._send_to = AsyncMock()
    srv._perf = Mock()
    srv._poke_flush = Mock()
    srv._kbd_changed = Mock()
    launch = _Launch()
    with patch.object(server.subprocess, "Popen", launch):
        try:
            yield srv, sess, pane, launch
        finally:
            launch.release.set()
            srv._stop_pipe(pane)


async def _start(srv, sess, launch):
    await srv._cmd_pipe_pane(None, sess, {"cmd": "one"})
    assert await asyncio.to_thread(launch.entered.wait, 5)


async def _finish(srv, launch):
    launch.release.set()
    await asyncio.gather(*list(srv._bg_tasks))


async def test_buffered_and_live_bytes_stay_in_order():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        for data in (b"a\x00", "한글".encode(), b"b"):
            srv._ingest_slice(pane, data)
        await _finish(srv, launch)
        sink = pane.pipe_proc
        srv._ingest_slice(pane, b"live")
        sink.close()
        await asyncio.to_thread(sink._t.join, 5)
        assert launch.children[0].stdin.received == b"a\x00" + "한글".encode() + b"blive"
        srv._send_to.assert_not_awaited()
        srv._log_error.assert_not_called()


async def test_turn_off_while_starting():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        await srv._cmd_pipe_pane(None, sess, {"cmd": ""})
        await _finish(srv, launch)
        assert pane.pipe_proc is None and launch.children[0].stopped


async def test_two_starts_keep_only_latest():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        srv.pipe_pane(sess, "one")
        assert len(srv._bg_tasks) == 1
        srv.pipe_pane(sess, "obsolete")
        srv.pipe_pane(sess, "two")
        srv._ingest_slice(pane, b"two")
        await _finish(srv, launch)
        assert launch.commands == ["one", "two"]
        old, current = launch.children
        assert old.stopped and pane.pipe_proc.proc is current and not current.stopped
        sink = pane.pipe_proc
        srv.pipe_pane(sess, "")
        await asyncio.to_thread(sink._t.join, 5)
        assert current.stopped and current.stdin.received == b"two"


async def test_pane_end_while_starting_still_delivers_its_output():
    for end in ("eof", "kill"):
        with _setup() as (srv, sess, pane, launch):
            await _start(srv, sess, launch)
            srv._ingest_slice(pane, "마지막 ".encode())
            srv._ingest_slice(pane, b"tail")
            srv._remove_pane_from_tree = Mock()
            srv.issue_registrations = Mock()
            if end == "eof":
                srv._pane_eof(pane)
            else:
                srv.kill_pane(sess, pane)
            assert pane.pipe_proc is None
            await _finish(srv, launch)
            child = launch.children[0]
            assert await harness.wait_for(lambda: child.stdin.closed)
            assert child.stdin.received == "마지막 tail".encode() and not child.stopped


async def test_last_pane_ending_the_server_still_delivers_its_output():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        srv._ingest_slice(pane, b"tail")
        srv._finish_pipe(pane)
        srv._close_issue_registrations = Mock()
        srv.shutdown()               # 마지막 패널이 닫혀 서버도 끝난다(exit-empty)
        await _finish(srv, launch)
        child = launch.children[0]
        assert await harness.wait_for(lambda: child.stdin.closed)
        assert child.stdin.received == b"tail" and not child.stopped


async def test_shutdown_waits_for_last_pipe_stdin_close():
    with _setup() as (srv, sess, pane, launch):
        loop = asyncio.get_running_loop()
        closing, release = asyncio.Event(), threading.Event()
        close = _Input.close
        finished = []
        srv._close_issue_registrations = lambda *_: finished.append(
            bool(launch.children and launch.children[0].stdin.closed))

        def hold(stream):
            loop.call_soon_threadsafe(closing.set)
            assert release.wait(5)
            close(stream)

        with patch.object(_Input, "close", hold):
            try:
                await _start(srv, sess, launch)
                srv._ingest_slice(pane, b"tail")
                srv._finish_pipe(pane)
                srv.sessions.clear()
                srv.shutdown()
                launch.release.set()
                await asyncio.wait_for(closing.wait(), 5)
                assert not finished
            finally:
                release.set()
                await asyncio.gather(*srv._bg_tasks)
        assert finished == [True] and launch.children[0].stdin.received == b"tail"


async def test_shutdown_bounds_stalled_pipe_start():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        srv._finish_pipe(pane)
        finished = asyncio.Event()
        srv._close_issue_registrations = lambda *_: finished.set()
        with patch.object(asyncio, "wait", AsyncMock(return_value=(set(), set()))) as wait:
            srv.shutdown()
            assert not finished.is_set()
            await asyncio.wait_for(finished.wait(), 5)
            assert [call.kwargs for call in wait.await_args_list] == [{"timeout": 2}]
        assert not launch.release.is_set()
        await _finish(srv, launch)


async def test_shutdown_continues_when_waiting_for_pipes_fails():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        srv._finish_pipe(pane)
        finished = asyncio.Event()
        srv._close_issue_registrations = lambda *_: finished.set()
        with patch.object(asyncio, "wait", AsyncMock(side_effect=AttributeError)):
            srv.shutdown()
            await asyncio.wait_for(finished.wait(), 5)
        srv._log_error.assert_called_once_with("settle_pipes")
        await _finish(srv, launch)


async def test_pane_end_before_launch_still_runs_the_command():
    with _setup() as (srv, sess, pane, launch):
        srv.pipe_pane(sess, "one")
        srv._ingest_slice(pane, b"all")
        srv._finish_pipe(pane)
        await _finish(srv, launch)
        child = launch.children[0]
        assert await harness.wait_for(lambda: child.stdin.closed)
        assert launch.commands == ["one"]
        assert child.stdin.received == b"all" and not child.stopped


async def test_shutdown_while_starting():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        srv._close_issue_registrations = Mock()
        srv.shutdown()
        assert pane.pipe_proc is None
        srv.pipe_pane(sess, "too late")
        await _finish(srv, launch)
        assert launch.commands == ["one"] and launch.children[0].stopped


async def test_pipe_starts_even_if_requester_leaves_during_spawn():
    for disconnect in (True, False):
        with _setup() as (srv, sess, pane, launch):
            client = ClientConn(None)
            client.session = sess
            srv.clients = [client]
            await srv._cmd_pipe_pane(client, sess, {"cmd": "one"})
            assert await asyncio.to_thread(launch.entered.wait, 5)
            if disconnect:
                srv.clients.remove(client)
            else:
                client.session = Session("other", Pane(-1, -1, 32, 4))
            await _finish(srv, launch)
            assert pane.pipe_proc.proc is launch.children[0]
            assert not launch.children[0].stopped


async def test_pane_close_and_shutdown_let_running_target_finish():
    with _setup() as (srv, sess, pane, launch):
        await _start(srv, sess, launch)
        await _finish(srv, launch)
        sink, child = pane.pipe_proc, launch.children[0]
        srv._close_issue_registrations = Mock()
        srv._ingest_slice(pane, b"tail")
        srv.shutdown()
        assert pane.pipe_proc is sink and not sink.closed
        srv._remove_pane_from_tree = Mock()
        srv.kill_pane(sess, pane)
        assert pane.pipe_proc is None
        await asyncio.to_thread(sink._t.join, 5)
        assert child.stdin.received == b"tail" and not child.stopped


async def test_pending_overflow_uses_existing_limit_and_message():
    with _setup() as (srv, sess, pane, launch):
        with patch.object(PipeSink, "MAX_PENDING", 4):
            await _start(srv, sess, launch)
            srv._ingest_slice(pane, b"1234")
            srv._log_error.assert_not_called()
            srv._ingest_slice(pane, b"5")
            srv._log_error.assert_called_once_with(
                "pipe_pane", "대상 명령이 출력을 안 읽어 1MiB 넘게 밀렸다 — pipe-pane 을 끊었다",
                exc=False)
            await _finish(srv, launch)
            assert pane.pipe_proc is None and launch.children[0].stopped


async def test_spawn_failure_keeps_log_and_reply_contract():
    with _setup() as (srv, sess, pane, launch):
        with patch.object(server.subprocess, "Popen", side_effect=OSError("failed")):
            await srv._cmd_pipe_pane(None, sess, {"cmd": "one"})
            await asyncio.gather(*list(srv._bg_tasks))
            assert pane.pipe_proc is None
            srv._log_error.assert_called_once_with("pipe_pane_spawn")
            srv._send_to.assert_not_awaited()


async def test_late_child_is_reaped_after_loop_closes():
    await asyncio.to_thread(_close_loop_during_spawn)


def _close_loop_during_spawn():
    srv = server.Server.__new__(server.Server)
    pane = Pane(-1, -1, 32, 4)
    sess = Session("test", pane)
    srv.sessions = {sess.name: sess}
    srv._close_issue_registrations = Mock()
    created = threading.Event()
    release = threading.Event()
    children = []
    popen = subprocess.Popen

    def delayed(*args, **kwargs):
        child = popen([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
        children.append(child)
        created.set()
        assert release.wait(10)
        return child

    async def stop():
        srv.pipe_pane(sess, "slow")
        assert await asyncio.to_thread(created.wait, 5)
        srv.shutdown()
        for task in list(srv._bg_tasks):
            task.cancel()
        await asyncio.gather(*srv._bg_tasks, return_exceptions=True)

    loop = asyncio.new_event_loop()
    try:
        with patch.object(server.subprocess, "Popen", delayed):
            loop.run_until_complete(stop())
            loop.close()
            release.set()
            assert children[0].wait(5) is not None
    finally:
        release.set()
        if not loop.is_closed():
            loop.close()
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
