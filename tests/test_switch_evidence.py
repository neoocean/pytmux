"""Tab-switch evidence follows the PTY receive boundary and goes to one client."""
import asyncio
import contextlib
import json
import time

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


async def _switch_to_target(srv, sess, requester, nudges):
    sess.active_index, sess.last_index = 0, 1
    requester.writer.frames.clear()
    nudges.clear()
    await srv._handle_cmd(requester, {"t": "cmd", "action": "select_window",
                                      "index": 1, "redraw": True})
    frames = requester.writer.frames
    assert [f["t"] for f in frames] == ["layout", "screen", "screen", "status"]
    return frames[-1]["switch_redraw"]


async def test_switch_skips_panes_at_a_shell_prompt_and_names_them_idle():
    """pytmux-939: 셸 프롬프트에 앉은 패널은 넛지해도 다시 그리기가 안 온다(실측 0 바이트) —
    흔들지 않고 `switch_redraw.idle` 로 밝힌다. 그래야 GUI 가 120ms 폴백을 안 기다린다."""
    srv, sess, requester, _, nudges = _switch_redraw_fixture()
    a, b = sess.tabs[1].window.panes()
    now = time.monotonic()
    a._fg_cache, b._fg_cache = (now, "cmd"), (now, "/bin/bash")
    mark = await _switch_to_target(srv, sess, requester, nudges)
    assert not nudges, nudges
    assert mark["nudged"] == [] and sorted(mark["idle"]) == sorted([a.id, b.id]), mark


async def test_switch_still_nudges_apps_claude_alt_screen_and_unknown_panes():
    """대조군(pytmux-939) — 셸 이름이어도 alt-screen·Claude 패널은 흔들고(682 의 붙잡기가
    지키는 다시 그리기다), 앱이 포그라운드이거나 이름을 아직 모르면(캐시 없음) 흔든다.
    `idle` 칸은 넛지가 있어도 늘 실린다(칸 자체가 «건너뛴 것을 밝힌다» 는 신호)."""
    srv, sess, requester, _, nudges = _switch_redraw_fixture()
    a, b = sess.tabs[1].window.panes()

    def alt(p):
        p._fg_cache, p.alt_active = (time.monotonic(), "bash"), True

    def claude(p):
        p._fg_cache, p._claude = (time.monotonic(), "bash"), "busy"

    def app(p):
        p._fg_cache = (time.monotonic(), "node")

    def unknown(p):
        p.__dict__.pop("_fg_cache", None)

    for case in (alt, claude, app, unknown):
        a.alt_active, a._claude = False, None
        b._fg_cache = (time.monotonic(), "cmd")
        case(a)
        mark = await _switch_to_target(srv, sess, requester, nudges)
        assert [p for p, _ in nudges] == [a.id], (case.__name__, nudges)
        assert mark["nudged"] == [a.id] and mark["idle"] == [b.id], (case.__name__, mark)


def test_switch_nudge_idle_reads_content_panes_and_shell_names():
    srv, sess, _, _, _ = _switch_redraw_fixture()
    pane = sess.tabs[1].window.panes()[0]
    pane.content = {"kind": "doc"}
    assert srv._switch_nudge_idle(pane), "프로세스 없는 콘텐츠 패널을 흔들었다"
    pane.content = None
    for name, idle in (("cmd", True), ("powershell", True), ("-zsh", False),
                       ("/usr/bin/fish", True), ("claude", False), ("", False)):
        pane._fg_cache = (time.monotonic(), name)
        assert srv._switch_nudge_idle(pane) is idle, name
