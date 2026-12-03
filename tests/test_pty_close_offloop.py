"""Closing a Windows PTY keeps both event loops and the output drain moving."""
import asyncio
from contextlib import asynccontextmanager
import threading
from types import SimpleNamespace

from harness import patched, wait_for
from pytmuxlib import conpty, pty_backend, ptyhost, ptyhostproto as proto
from pytmuxlib.model import Pane, Split
from pytmuxlib.serverio import ServerIOMixin
from test_inproc_spawn import _FakePty, _existing_session, _input, _server


class _BlockedClose(_FakePty):
    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def close(self):
        self.started.set()
        # A synchronous-close mutation must eventually give the loop back.
        self.release.wait(8)
        super().close()
        self.finished.set()


@asynccontextmanager
async def _connected_host():
    host = ptyhost.PtyHost()
    with patched(pty_backend, IS_WINDOWS=True):
        serving = asyncio.create_task(host.serve("tcp:127.0.0.1:0"))
        writer = None
        try:
            assert await wait_for(lambda: host._server is not None)
            addr = host._server.sockets[0].getsockname()
            reader, writer = await asyncio.open_connection(*addr[:2])
            hello = await asyncio.wait_for(proto.read_frame(reader), 2)
            assert hello == ("json", {"op": "hello"})
            yield host, serving, reader, writer
        finally:
            if writer is not None:
                writer.close()
                await writer.wait_closed()
            if not serving.done() and host._stop is not None:
                host._stop.set()
            await asyncio.wait_for(serving, 5)


async def test_host_closing_pane_does_not_block_input_or_ping():
    closing = _BlockedClose()
    other = _FakePty()
    async with _connected_host() as (host, _, reader, writer):
        host.panes[1] = ptyhost._PaneEntry(1, closing, 80, 24, closing.pid)
        host.panes[2] = ptyhost._PaneEntry(2, other, 80, 24, other.pid)
        try:
            writer.write(proto.encode_json({"op": "close", "pane": 1}))
            writer.write(proto.encode_data(2, b"typing"))
            writer.write(proto.encode_json({"op": "ping"}))
            await writer.drain()
            assert await wait_for(closing.started.is_set, step=0.01)
            pong = await asyncio.wait_for(proto.read_frame(reader), 2)
            assert pong == ("json", {"op": "pong"})
            assert other.log == [("write", b"typing")]
            assert 1 not in host.panes
            assert not await wait_for(closing.finished.is_set, timeout=0.05, step=0.01)
        finally:
            closing.release.set()
        assert await wait_for(closing.finished.is_set, step=0.01)


async def test_host_shutdown_waits_for_close():
    closing = _BlockedClose()
    async with _connected_host() as (host, serving, _, writer):
        host.panes[1] = ptyhost._PaneEntry(1, closing, 80, 24, closing.pid)
        try:
            await proto.write_frame(writer, proto.encode_json({"op": "close", "pane": 1}))
            assert await wait_for(closing.started.is_set, step=0.01)
            assert not host.panes
            await proto.write_frame(writer, proto.encode_json({"op": "shutdown"}))
            assert await wait_for(host._stop.is_set, step=0.01)
            assert not await wait_for(serving.done, timeout=0.05, step=0.01)
        finally:
            closing.release.set()
        assert await wait_for(serving.done, step=0.01)
        assert closing.finished.is_set()


async def test_inproc_eof_removes_pane_and_notifies_while_close_is_pending():
    srv = _server()
    srv._bg_tasks = None
    sess, other = _existing_session(srv)
    closing = _BlockedClose()
    pane = Pane(closing.pid, -1, 80, 24)
    pane.pty = closing
    split = Split("lr", other, pane)
    other.parent = pane.parent = split
    sess.active_window.root = split
    sess.active_window.invalidate_panes()
    client = SimpleNamespace(session=sess)
    srv.clients.append(client)
    notices = []

    async def send_full(target):
        notices.append((target, target.session.active_window.panes()))

    try:
        with patched(pty_backend, IS_WINDOWS=True), patched(
                srv, _send_full=send_full, sync_pane_focus=lambda _sess: None):
            srv._pane_eof(pane)
            assert await wait_for(closing.started.is_set, step=0.01)
            _input(srv, sess, other, b"typing")
            assert other.pty.log == [("write", b"typing")]
            assert sess.active_window.panes() == [other]
            assert await wait_for(lambda: notices == [(client, [other])], step=0.01)
            assert not await wait_for(closing.finished.is_set, timeout=0.05, step=0.01)
    finally:
        closing.release.set()
    assert await wait_for(closing.finished.is_set, step=0.01)


async def test_inproc_shutdown_waits_for_close():
    srv = _server()
    srv._bg_tasks = None
    _, pane = _existing_session(srv)
    closing = pane.pty = _BlockedClose()
    stopped = asyncio.Event()
    with patched(pty_backend, IS_WINDOWS=True), patched(
            ServerIOMixin, shutdown=lambda self: stopped.set()):
        try:
            srv._pane_eof(pane)
            assert await wait_for(closing.started.is_set, step=0.01)
            assert pane.pty is None and not srv.sessions
            srv.shutdown()
            assert not await wait_for(stopped.is_set, timeout=0.05, step=0.01)
        finally:
            closing.release.set()
        assert await wait_for(stopped.is_set, step=0.01)
        assert closing.finished.is_set()


def _owned(cp):
    with patched(conpty, _pool_take=lambda: None,
                 _pool_refill_async=lambda: None, _ConPty=lambda *_: cp):
        return pty_backend._OwnedConPty(["fake"], cols=80, rows=24, cwd=None, env=None)


async def test_owned_conpty_close_drains_paused_output_before_releasing_handles():
    native = conpty._ConPty.__new__(conpty._ConPty)
    native._hpc, native._write, native._read, native._proc = 1, 2, 3, 4
    native._closed = False
    native._exit = None
    native._resize_lock = threading.Lock()
    native._write_lock = threading.Lock()
    native._proc_lock = threading.Lock()
    native._wait_lock = threading.Lock()
    first_read = threading.Event()
    close_started = threading.Event()
    consume = threading.Event()
    eof = threading.Event()
    watcher_ready = threading.Event()
    watcher_exit = threading.Event()
    hangup_finished = threading.Event()
    released = []

    def read_file(handle, buf, size, count, overlapped):
        assert handle == 3
        if not first_read.is_set():
            first_read.set()
            assert close_started.wait(8)
        elif not consume.is_set():
            consume.set()
        else:
            assert eof.wait(8)
            return False
        buf[0] = ord("x")
        count._obj.value = 1
        return True

    def close_console(handle):
        assert handle == 1
        close_started.set()
        assert consume.wait(1), "ClosePseudoConsole could not flush output"
        assert not released
        eof.set()
        hangup_finished.set()

    def wait_for_process(_timeout_ms):
        watcher_ready.set()
        watcher_exit.wait(8)
        return None

    api = SimpleNamespace(ReadFile=read_file, CloseHandle=released.append,
                          GetExitCodeProcess=lambda *_: False)
    with patched(conpty, _k32=api, _close_pc=close_console, _HPCON=lambda: 0,
                 _HANDLE=lambda: 0), patched(
            native, pid=42, spawn=lambda *_a, **_kw: None,
            wait=wait_for_process):
        pty = _owned(native)
        received = []
        pty.start_reader(asyncio.get_running_loop(), received.append, lambda: None)
        try:
            assert await wait_for(first_read.is_set, step=0.01)
            assert await wait_for(watcher_ready.is_set, step=0.01)
            pty.pause_reader()
            done = pty.begin_close()
            assert await wait_for(hangup_finished.is_set, timeout=2, step=0.01)
            assert not released and not done.done()
            watcher_exit.set()
            assert await wait_for(done.done, timeout=3, step=0.01)
            done.result()
            assert consume.is_set() and not received
            assert released == [2, 3, 4]
        finally:
            close_started.set()
            eof.set()
            watcher_exit.set()
            assert await wait_for(pty.begin_close().done, step=0.01)


async def test_owned_conpty_natural_exit_still_delivers_the_last_output():
    # 자식이 스스로 끝나면 감시 스레드가 닫기를 시작한다. 그 뒤 파이프에 남은 마지막
    # 출력(셸의 마지막 줄)은 명시적 닫기와 달리 버리지 않고 건넨 다음 EOF 를 낸다.
    closed = threading.Event()
    chunks = [b"last line"]

    def read(_size):
        assert closed.wait(8)
        return chunks.pop(0) if chunks else b""

    cp = SimpleNamespace(pid=42, spawn=lambda *_a, **_kw: None, wait=lambda _ms: 0,
                         read=read, close=closed.set, terminate=lambda: None)
    pty = _owned(cp)
    received = []
    eof = asyncio.Event()
    pty.start_reader(asyncio.get_running_loop(), received.append, eof.set)
    try:
        assert await wait_for(eof.is_set, step=0.01)
        assert received == [b"last line"]
    finally:
        closed.set()
        assert await wait_for(pty.begin_close().done, step=0.01)


async def test_owned_conpty_natural_exit_explicit_close_and_shutdown_share_one_worker():
    started = threading.Event()
    release = threading.Event()
    calls = []

    def close_console():
        calls.append("close")
        started.set()
        assert release.wait(8)

    cp = SimpleNamespace(pid=42, spawn=lambda *_a, **_kw: None, wait=lambda _ms: 0,
                         read=lambda _size: b"" if release.wait(8) else b"x",
                         close=close_console, terminate=lambda: None)
    pty = _owned(cp)
    srv = _server()
    srv._bg_tasks = None
    _, pane = _existing_session(srv)
    pane.pty = pty
    eof = asyncio.Event()
    stopped = asyncio.Event()
    pty.start_reader(asyncio.get_running_loop(), lambda _data: None, eof.set)
    with patched(pty_backend, IS_WINDOWS=True), patched(
            ServerIOMixin, shutdown=lambda self: stopped.set()):
        try:
            assert await wait_for(started.is_set, step=0.01)  # watcher owns close
            natural = pty._close_done
            explicit = pty.begin_close()                     # explicit close
            srv.shutdown()                                   # same PTY still in the tree
            assert not await wait_for(stopped.is_set, timeout=0.05, step=0.01)
        finally:
            release.set()
            assert await wait_for(lambda: pty._close_done.done(), step=0.01)
        await asyncio.wrap_future(natural)
        await asyncio.wrap_future(explicit)
        assert await wait_for(stopped.is_set, step=0.01)
        pty.close()
        assert calls == ["close"]
        assert explicit is natural
        assert not await wait_for(eof.is_set, timeout=0.05, step=0.01)
