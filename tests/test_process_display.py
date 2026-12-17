"""프로세스 표시와 미리보기의 루프·수명 경계."""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from harness import wait_for
from pytmuxlib import proc
from pytmuxlib.model import Pane, Session, Tab, Window
from pytmuxlib.server import Server


def _display_server(count):
    srv = Server.__new__(Server)
    panes = [Pane(i + 10, -1, 20, 4) for i in range(count)]
    sess = Session("test", panes[0])
    sess.tabs = [Tab(i, "old", Window(p)) for i, p in enumerate(panes)]
    for tab in sess.tabs:
        tab.window.auto_rename = True
    srv.sessions = {sess.name: sess}
    srv.clients = [SimpleNamespace(session=sess, remote_view=None)]
    srv.running = True
    srv._broadcast_status = lambda s: None
    return srv, sess, panes


async def test_win_autorename_one_table_rechecks_targets():
    srv, sess, panes = _display_server(20)
    original_tabs = list(sess.tabs)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    threads = []

    def snapshot():
        threads.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return ({**{p: "Cmd.EXE" for p in range(10, 30)}, 40: "Child.exe"},
                {10: [40]})

    with patch.object(proc, "_win_proc_table", snapshot):
        task = asyncio.create_task(srv._win_autorename())
        try:
            await asyncio.wait_for(entered.wait(), 5)
            sess.tabs.pop(1)
            panes[2].child_pid = 100
            panes[3].reinit(panes[3].child_pid, -1, 20, 4)
            sess.tabs[-1].window.auto_rename = False
        finally:
            release.set()
        await task
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    assert original_tabs[0].name == "Child"
    assert [t.name for t in original_tabs[1:4]] == ["old"] * 3
    assert [t.name for t in original_tabs[4:-1]] == ["Cmd"] * 15
    assert original_tabs[-1].name == "old"
    assert not hasattr(panes[2], "_fg_cache")

async def test_cold_tree_waits_once_and_coalesces():
    srv, sess, panes = _display_server(20)
    client = srv.clients[0]
    sent = []
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    threads = []

    def snapshot():
        threads.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return {p.child_pid: "ssh.exe" for p in panes}, {}

    async def send(c, msg):
        sent.append(msg)

    srv._send_to = send
    with (patch.object(proc, "_win_proc_table", snapshot),
          patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True)):
        requests = [asyncio.create_task(srv._handle_cmd(client, {"action": "request_tree"}))
                    for _ in range(2)]
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert not sent
            sess.tabs.pop()
        finally:
            release.set()
        await asyncio.gather(*requests)
        await srv._handle_cmd(client, {"action": "request_tree"})
    assert len(sent) == 3 and len(threads) == 1 and threads[0] != threading.get_ident()
    for msg in sent:
        windows = msg["sessions"][0]["windows"]
        assert len(windows) == 19
        assert all(w["panes"][0]["cmd"] == "ssh" and w["panes"][0]["remote"]
                   for w in windows)


async def test_cold_tree_discards_disconnected_client():
    srv, sess, panes = _display_server(1)
    client = srv.clients[0]
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()

    def snapshot():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return {}, {}

    with (patch.object(proc, "_win_proc_table", snapshot),
          patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True)):
        task = asyncio.create_task(srv._warm_tree(client, sess))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            srv.clients.remove(client)
        finally:
            release.set()
        assert not await task


async def test_late_tree_replaced_and_cancelled_without_cancelling_lookup():
    srv, sess, _ = _display_server(1)
    client = srv.clients[0]
    client.writer = SimpleNamespace(close=lambda: None)
    srv._log_error = lambda *a, **kw: None
    srv._FG_WAIT = 0
    lookup = asyncio.get_running_loop().create_future()
    srv._queue_fg = lambda panes: {lookup} if panes else set()
    waiting = asyncio.Event()
    wait = asyncio.wait

    async def blocked(tasks):
        waiting.set()
        return await wait(tasks)

    with patch.object(asyncio, "wait", blocked):
        try:
            for _ in range(2):
                waiting.clear()
                assert await srv._warm_tree(client, sess)
                await waiting.wait()
            live = [t for t in srv._bg_tasks if not t.done() and not t.cancelling()]
            assert len(live) == 1
            srv._drop_slow_client(client)
            assert live[0].cancelling() and not lookup.done()
        finally:
            for task in srv._bg_tasks:
                task.cancel()
            await asyncio.gather(*srv._bg_tasks, return_exceptions=True)
            assert not lookup.done()
            lookup.set_result(None)


async def test_disconnect_cancels_the_switcher_correction_but_not_the_lookup():
    from test_server import _switch_redraw_fixture

    srv, sess, client, _, _ = _switch_redraw_fixture()
    for pane in sess.tabs[1].window.panes():
        pane._fg_cache = (0.0, None)
    srv._log_error = lambda *a, **kw: None
    client.writer.close = lambda: None
    lookup = asyncio.get_running_loop().create_future()
    srv._queue_fg = lambda panes: {lookup} if panes else set()
    srv._status_msg(sess, full=False, client=client)
    job = client._fg_status[1]
    try:
        srv._drop_slow_client(client)
        await asyncio.wait({job}, timeout=5)
        assert job.cancelled() and not lookup.done() and not client.writer.frames
    finally:
        job.cancel()
        lookup.set_result(None)


async def test_switcher_sends_one_correction_after_shared_lookup():
    from test_server import _switch_redraw_fixture

    srv, sess, client, _, _ = _switch_redraw_fixture()
    panes = sess.tabs[1].window.panes()
    for i, pane in enumerate(panes):
        pane._fg_cache = (0.0, None)
        pane.child_pid = 40 + i
    with (patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True),
          patch.object(proc, "_win_proc_table",
                       return_value=({40: "ssh.exe", 41: "Cmd.exe"}, {})) as snapshot):
        for _ in range(2):
            msg = srv._status_msg(sess, full=False, client=client)
            assert [p["cmd"] for p in msg["windows"][1]["panes"]] == ["", ""]
        await client._fg_status[1]
    assert snapshot.call_count == 1
    frames = client.writer.frames
    assert [f["t"] for f in frames] == ["status"]
    rows = frames[0]["windows"][1]["panes"]
    assert [(p["cmd"], p["remote"]) for p in rows] == [("ssh", True), ("Cmd", False)]


async def test_preview_rows_shared_only_within_flush():
    from pytmuxlib.model import ClientConn

    srv, sess, panes = _display_server(2)
    srv.single_border = False
    srv._session_size = lambda s: (20, 4)
    pane = panes[1]
    pane.feed(b"first")
    clients = [ClientConn(None) for _ in range(4)]
    for c in clients:
        c.session, c.preview_wid = sess, sess.tabs[1].wid
    with patch.object(pane, "preview_rows", wraps=pane.preview_rows) as build:
        first = srv._tab_previews(clients, sess)
        assert build.call_count == 1 and len(first) == 4
        assert all(msg == first[clients[0]][0] for msg, stamp in first.values())
        for c in clients:
            c._preview_last_at = 0
        assert not srv._tab_previews(clients, sess)
        pane.feed(b" second")
        second = srv._tab_previews(clients, sess)
        assert build.call_count == 2 and len(second) == 4
        assert first[clients[0]][0] != second[clients[0]][0]


def test_short_copy_reads_only_selected_packed_rows():
    pane = Pane(-1, -1, 20, 4)
    pane.feed("".join(f"행{i:03d}\r\n" for i in range(110)).encode())
    history = pane.screen.history
    packed = history.top
    reads = []

    class Counted:
        def __getitem__(self, i):
            reads.append(i)
            return packed[i]

        def __len__(self):
            return len(packed)

        def __iter__(self):
            raise AssertionError("짧은 복사에서 이력 전체를 순회했다")

    assert pane.extract_range(0, 0, 100, 19).splitlines() == [
        f"행{i:03d}" for i in range(101)]
    history.top = Counted()
    assert pane.extract_range(55, 19, 54, 0) == "행054\n행055"
    assert reads == [54, 55]
    reads.clear()
    n = len(packed)
    assert pane.extract_range(n, 0, n + 1, 19) == f"행{n:03d}\n행{n+1:03d}"
    assert not reads

async def test_live_autorename_loop_dispatches_one_off_thread_snapshot():
    srv, sess, panes = _display_server(20)
    done = asyncio.Event()
    srv._broadcast_status = lambda sess: done.set()
    srv._sweep_stale_kbd = srv._sweep_stale_mouse = lambda: None
    threads = []

    def snapshot():
        threads.append(threading.get_ident())
        return {p.child_pid: "Cmd.exe" for p in panes}, {}

    with (patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True),
          patch.object(proc, "IS_WINDOWS", True), patch.object(proc, "_win_proc_table", snapshot)):
        task = asyncio.create_task(srv._autorename_loop())
        try:
            await asyncio.wait_for(done.wait(), 10)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    assert all(t.name == "Cmd" for t in sess.tabs)


async def test_failed_name_lookup_still_finishes_waiters():
    """이름을 못 구해도(예외) 기다리던 쪽은 풀리고 같은 패널을 다시 묻지 않는다."""
    srv, sess, panes = _display_server(2)
    logged = []
    srv._log_error = lambda where, *a, **k: logged.append(where)
    calls = []

    def broken():
        calls.append(1)
        raise ValueError("snapshot")

    with (patch.object(proc, "_win_proc_table", broken),
          patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True)):
        while missing := [p for p in panes if not srv._fg_cache_entry(p)[0]]:
            assert len(calls) < 2, "실패한 조회를 되풀이한다"
            await asyncio.wait_for(asyncio.gather(*srv._queue_fg(missing)), 5)
    assert len(calls) == 1 and logged == ["foreground_names"]
    assert [srv._fg_command_cached(p) for p in panes] == [None, None]


async def test_slow_name_lookup_answers_at_the_deadline_and_fills_later():
    srv, sess, panes = _display_server(2)
    srv._FG_WAIT = 0.05
    client = srv.clients[0]
    release = threading.Event()
    sent = []

    async def send(c, msg):
        sent.append([w["panes"][0]["cmd"] for w in msg["sessions"][0]["windows"]])

    def snapshot():
        assert release.wait(10)
        return {p.child_pid: "Cmd.exe" for p in panes}, {}

    srv._send_to = send

    with (patch.object(proc, "_win_proc_table", snapshot),
          patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True)):
        try:
            await asyncio.wait_for(srv._handle_cmd(client, {"action": "request_tree"}), 5)
            assert sent == [["", ""]]
            waiting = set(srv._queue_fg(panes))
            assert len(waiting) == 1          # 시한이 지나도 공유 조회는 살아 있다
            assert await asyncio.wait_for(
                srv._wait_fg(lambda: panes, lambda: True), 5)
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(*waiting), 5)
        await asyncio.wait_for(asyncio.gather(*srv._bg_tasks), 5)
    assert sent == [["", ""], ["Cmd", "Cmd"]]     # 이름이 차면 열린 목록에 한 번 더 간다


async def test_blocked_name_lookup_does_not_hold_loop_shutdown():
    entered, release = threading.Event(), threading.Event()

    def blocked():
        entered.set()
        release.wait(30)
        return {}, {}

    async def serve():
        srv, _, panes = _display_server(1)
        srv._queue_fg(panes)
        assert await wait_for(entered.is_set, timeout=30)

    def run():
        began = time.monotonic()
        asyncio.run(serve())
        return time.monotonic() - began

    with (patch.object(proc, "_win_proc_table", blocked),
          patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True)):
        job = asyncio.create_task(asyncio.to_thread(run))
        try:
            done, _ = await asyncio.wait([job], timeout=10)
            assert done, "멎은 조회가 루프 종료를 붙잡았다"
        finally:
            release.set()
            await job


async def test_posix_autorename_drops_a_name_from_before_respawn():
    srv, sess, panes = _display_server(1)
    srv._sweep_stale_kbd = srv._sweep_stale_mouse = lambda: None

    def lookup(pane):
        pane.child_pid += 1          # 조회하는 사이 셸이 다시 떴다
        srv.running = False
        return "oldapp"

    srv._fg_command = lookup
    with patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", False):
        await asyncio.wait_for(srv._autorename_loop(), 10)
    assert sess.tabs[0].name == "old" and not srv._fg_cache_entry(panes[0])[0]


async def test_switcher_correction_follows_a_pane_added_while_it_is_sent():
    from pytmuxlib import serverio
    from test_server import _switch_redraw_fixture

    srv, sess, client, _, _ = _switch_redraw_fixture()
    panes = sess.tabs[1].window.panes()
    for i, pane in enumerate(panes):
        pane._fg_cache = (0.0, None)
        pane.child_pid = 40 + i
    write = serverio.write_msg

    async def slow(writer, msg):
        await write(writer, msg)
        if len(client.writer.frames) == 1:
            panes[1].child_pid = 42           # 보내는 사이 셸이 다시 떴다
            srv._status_msg(sess, full=False, client=client)

    with (patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True),
          patch.object(serverio, "write_msg", slow),
          patch.object(proc, "_win_proc_table",
                       return_value=({40: "ssh.exe", 41: "Cmd.exe", 42: "vim.exe"}, {}))):
        srv._status_msg(sess, full=False, client=client)
        await asyncio.wait_for(client._fg_status[1], 10)
    assert [[p["cmd"] for p in f["windows"][1]["panes"]] for f in client.writer.frames] == [
        ["ssh", "Cmd"], ["ssh", "vim"]]


async def test_switcher_lookup_finishes_during_correction_drain():
    from pytmuxlib import serverio
    from test_server import _switch_redraw_fixture

    srv, sess, client, _, _ = _switch_redraw_fixture()
    panes = sess.tabs[1].window.panes()
    for i, pane in enumerate(panes):
        pane._fg_cache = (0.0, None)
        pane.child_pid = 40 + i
    write = serverio.write_msg
    sent = []

    async def drain(writer, msg):
        sent.append(msg["windows"][1]["panes"][1]["cmd"])
        await write(writer, msg)
        if len(sent) == 1:
            panes[1].child_pid = 42
            blank = srv._status_msg(sess, full=False, client=client)
            assert blank["windows"][1]["panes"][1]["cmd"] == ""
            srv._spawn(srv._send_to(client, blank), "blank_status")
            await asyncio.gather(*srv._queue_fg(panes))
            assert srv._fg_command_cached(panes[1]) == "vim"

    with (patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", True),
          patch.object(serverio, "write_msg", drain),
          patch.object(proc, "_win_proc_table",
                       return_value=({40: "ssh.exe", 41: "Cmd.exe", 42: "vim.exe"}, {}))):
        srv._status_msg(sess, full=False, client=client)
        await client._fg_status[1]
        await asyncio.gather(*srv._bg_tasks)
    assert sent == ["Cmd", "", "vim"], sent


async def test_posix_autorename_keeps_a_name_given_during_the_lookup():
    srv, sess, panes = _display_server(1)
    srv._sweep_stale_kbd = srv._sweep_stale_mouse = lambda: None

    def lookup(pane):
        srv.rename_window(sess, "mine")
        srv.running = False
        return "vim"

    srv._fg_command = lookup
    with patch("pytmuxlib.servertree.pty_backend.IS_WINDOWS", False):
        await asyncio.wait_for(srv._autorename_loop(), 10)
    assert sess.tabs[0].name == "mine"
