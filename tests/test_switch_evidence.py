"""Tab-switch evidence follows the PTY receive boundary and goes to one client."""
import asyncio
import contextlib
import json

from harness import patched
from pytmuxlib import pty_backend, ptyhost, ptyhostproto, serverpty
from pytmuxlib.ptyhostclient import PtyHostClient
from test_ptyhost import _FakeWriter, _GatedFakePty, _spawn_msg
from test_redraw_nudge import _Loop
from test_server import _switch_redraw_fixture


class _Pty(pty_backend.PtyProcess):
    def set_winsize(self, rows, cols):
        pass


def _fixture():
    srv, sess, requester, observer, _ = _switch_redraw_fixture()
    del srv._nudge_winsize
    window = sess.tabs[1].window
    for pane in window.panes():
        pane.pty = _Pty()
    return srv, window, requester, observer


def _screen(srv, pane, client, *, full=False):
    rows, cursor = pane.render(True)
    msg = srv._screen_frame(client, pane.id, rows, cursor, pane._last_wrap,
                            pane._last_top, pane.scroll, pane=pane, full=full)
    return msg if full else json.loads(msg[4:])


async def test_switch_evidence_marks_each_pane_once_for_requester():
    srv, window, requester, observer = _fixture()
    srv.loop = _Loop()
    with patched(pty_backend, IS_WINDOWS=True):
        await srv._handle_cmd(requester, {"t": "cmd", "action": "select_window",
                                          "index": 1, "redraw": True})
    frames = requester.writer.frames
    assert [f["t"] for f in frames] == ["layout", "screen", "screen", "status"]
    assert all("switch" not in f for f in frames)
    switch = frames[-1]["switch_redraw"]["id"]

    for pane in window.panes():
        srv._on_pane_data(pane, b"before")
        assert "switch" not in _screen(srv, pane, requester)
    for _, restore, args in srv.loop.later:
        restore(*args)
    for pane in window.panes():
        srv._on_pane_data(pane, b"after")
        assert "switch" not in _screen(srv, pane, observer)
        frame = _screen(srv, pane, requester)
        assert frame["t"] == "screen-delta"
        assert frame.get("switch") == switch
        assert "switch" not in _screen(srv, pane, requester)


async def test_switch_evidence_ignores_pre_restore_feed_backlog():
    srv, window, requester, _ = _fixture()
    srv.loop = asyncio.get_running_loop()
    pane = window.active_pane
    with patched(pty_backend, IS_WINDOWS=False), patched(serverpty, FEED_SLICE=4):
        srv._on_pane_data(pane, b"queued before restore")
        assert pane._feedbuf and pane._fed_bytes == 0
        srv._nudge_window_for_switch(window, 17, requester)
        await pane._feed_task
        assert pane._fed_bytes == pane._rx_bytes
        assert "switch" not in _screen(srv, pane, requester, full=True)

        srv._on_pane_data(pane, b"post")
        assert _screen(srv, pane, requester, full=True).get("switch") == 17


async def test_switch_evidence_accounts_for_coalesced_pre_restore_output():
    srv, window, requester, _ = _fixture()
    srv.loop = asyncio.get_running_loop()
    pane = window.active_pane
    pane.feed(b"\x1b[?1049h")
    repaint = b"\x1b[H\x1b[2J\x1b[1;1H" + b"x" * 1200 + b"\x1b[0m"
    with patched(pty_backend, IS_WINDOWS=False), patched(serverpty, FEED_SLICE=1024):
        srv._on_pane_data(pane, repaint * 3)
        assert len(pane._feedbuf) < len(repaint) * 2
        srv._nudge_window_for_switch(window, 18, requester)
        await pane._feed_task
        assert "switch" not in _screen(srv, pane, requester)

        srv._on_pane_data(pane, b"+")
        assert _screen(srv, pane, requester).get("switch") == 18


def test_switch_evidence_replaces_previous_arm_and_restore_timer():
    srv, window, requester, observer = _fixture()
    pane = window.active_pane
    srv.loop = _Loop()
    with patched(pty_backend, IS_WINDOWS=False):
        srv._nudge_window_for_switch(window, 31, requester)
    with patched(pty_backend, IS_WINDOWS=True):
        srv._nudge_window_for_switch(window, 32, requester)
        srv._nudge_window_for_switch(window, 33, observer)
    _, stale_restore, args = srv.loop.later[0]
    stale_restore(*args)
    srv._on_pane_data(pane, b"between")
    assert "switch" not in _screen(srv, pane, requester)
    assert "switch" not in _screen(srv, pane, observer)

    for _, restore, args in srv.loop.later[len(window.panes()):]:
        restore(*args)
    srv._on_pane_data(pane, b"latest")
    assert "switch" not in _screen(srv, pane, requester)
    assert _screen(srv, pane, observer).get("switch") == 33


async def test_switch_full_waits_for_status_even_if_output_arrives_during_layout():
    srv, window, requester, _ = _fixture()
    pane = window.active_pane
    writer = requester.writer
    writer.layout_gates = asyncio.Queue()
    with patched(pty_backend, IS_WINDOWS=False), patched(srv, _fg_command_cached=lambda p: ""):
        task = asyncio.create_task(srv._handle_cmd(
            requester, {"t": "cmd", "action": "select_window", "index": 1, "redraw": True}))
        try:
            gate = await asyncio.wait_for(writer.layout_gates.get(), 2)
            srv._on_pane_data(pane, b"already redrawn")
            gate.set()
        except BaseException:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            raise
        await task

    assert all("switch" not in frame for frame in writer.frames)
    assert pane.dirty
    switch = writer.frames[-1]["switch_redraw"]["id"]
    frame = _screen(srv, pane, requester)
    assert frame["t"] == "screen"
    assert frame.get("switch") == switch


async def _decode(raw):
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    frames = []
    while (frame := await ptyhostproto.read_frame(reader)) is not None:
        kind, msg = frame
        assert kind == "json"
        frames.append(msg)
    return frames


async def test_host_switch_evidence_requires_matching_ack_and_later_output():
    srv, window, requester, _ = _fixture()
    srv.loop = asyncio.get_running_loop()
    client = srv._pty_host = PtyHostClient(srv.loop)
    client.writer = _FakeWriter()
    pane = window.active_pane
    pane.pty = client.make_pane(1, pane.cols, pane.rows)
    srv._attach_reader(pane)
    with patched(pty_backend, IS_WINDOWS=False):
        srv._nudge_window_for_switch(window, 41, requester)
    bump, restore = await _decode(client.writer.buf)
    assert bump == {"op": "resize", "pane": 1, "cols": pane.cols, "rows": pane.rows - 1}
    assert restore == {"op": "resize", "pane": 1, "cols": pane.cols, "rows": pane.rows,
                       "switch": 41}

    srv._on_pane_data(pane, b"before")
    assert "switch" not in _screen(srv, pane, requester)
    client._dispatch_json({"op": "resize_ack", "pane": 1, "switch": 40})
    srv._on_pane_data(pane, b"stale")
    assert "switch" not in _screen(srv, pane, requester)

    log = []

    class Writer(_FakeWriter):
        def write(self, raw):
            assert log == [("r", pane.rows, pane.cols)]
            super().write(raw)

    host = ptyhost.PtyHost()
    writer = host._writer = Writer()
    host.panes[1] = ptyhost._PaneEntry(1, _GatedFakePty(None, log), pane.cols, pane.rows, 1)
    await host._on_control(restore, writer)
    assert log == [("r", pane.rows, pane.cols)]

    client.reader = asyncio.StreamReader()
    client.reader.feed_data(writer.buf)
    client.reader.feed_data(ptyhostproto.encode_data(1, b"after"))
    client.reader.feed_eof()
    await client._read_loop()
    assert _screen(srv, pane, requester).get("switch") == 41
    assert "switch" not in _screen(srv, pane, requester)


async def test_host_ack_only_for_applied_switch_resize_in_spawn_queue():
    host = ptyhost.PtyHost()
    writer = host._writer = _FakeWriter()
    log = []

    class Pty(_GatedFakePty):
        def set_winsize(self, rows, cols):
            if rows == 99:
                raise OSError("resize failed")
            assert not writer.buf
            super().set_winsize(rows, cols)

    async def spawn(msg):
        host.panes[1] = ptyhost._PaneEntry(1, Pty(None, log), 80, 24, 1)

    host._spawn_queue[1] = []
    for rows, fields in ((25, {}), (99, {"switch": 50}), (24, {"switch": 51})):
        await host._on_control({"op": "resize", "pane": 1, "cols": 80,
                                "rows": rows, **fields}, writer)
    assert not writer.buf and not log
    with patched(host, _spawn=spawn):
        await host._spawn_and_reply(_spawn_msg(1), 1)
    assert log == [("r", 25, 80), ("r", 24, 80)]
    assert await _decode(writer.buf) == [
        {"op": "resize_ack", "pane": 1, "switch": 51},
        {"op": "spawned", "pane": 1, "pid": 1},
    ]
