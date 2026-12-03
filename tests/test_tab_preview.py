"""탭 호버 미리보기의 연결별 구독과 읽기 전용 화면 스냅샷."""
import asyncio
import time

from harness import hush_pane, server_only, teardown, wait_for
from pytmuxlib import ipc
from pytmuxlib.model import Pane
from pytmuxlib.protocol import read_msg, write_msg


async def _read_until(reader, match, *, no_preview=False):
    async with asyncio.timeout(5):
        while True:
            msg = await read_msg(reader)
            assert msg is not None, "서버 연결이 닫혔다"
            if no_preview:
                assert msg["t"] != "tab_preview", msg
            if match(msg):
                return msg


async def _check_no_preview(reader, writer):
    # 같은 소켓의 다음 명령 응답까지 읽어 그 앞에 미리보기가 없었는지 확인한다.
    await write_msg(writer, {"t": "cmd", "action": "request_tree"})
    await _read_until(reader, lambda m: m["t"] == "tree", no_preview=True)


async def test_tab_preview_subscription():
    srv, task, sock = await server_only()
    writers = []
    try:
        cols, rows = 180, 55
        sess = srv.ensure_default_session(cols, rows)
        tab = sess.active_tab
        pane = tab.window.active_pane
        assert hush_pane(pane)

        async def attach():
            reader, writer = await ipc.open_connection(sock)
            writers.append(writer)
            await write_msg(writer, {"t": "hello", "cols": cols, "rows": rows,
                                     "token": srv.auth_token})
            await _read_until(reader, lambda m: m["t"] == "status")
            return reader, writer

        reader, writer = await attach()
        other_reader, other_writer = await attach()
        client = srv.clients[0]

        flushed_at = 0.0
        flush_to_client = srv._flush_to_client

        async def track_flush(target, *args, **kwargs):
            nonlocal flushed_at
            started_at = time.monotonic()
            await flush_to_client(target, *args, **kwargs)
            if target is client:
                flushed_at = started_at

        srv._flush_to_client = track_flush

        async def subscribe(wid, on):
            await write_msg(writer, {"t": "cmd", "action": "tab_preview",
                                     "wid": wid, "on": on})

        await write_msg(writer, {"t": "cmd", "action": "new_window"})
        await _read_until(reader, lambda m: m["t"] == "layout" and
                          all(p["id"] != pane.id for p in m["panes"]))
        active_wid = sess.active_tab.wid
        assert len(sess.tabs) == 2

        # 예전 격자 좌표를 남겨 두고, 미리보기가 현재 세션 크기로 다시 재는지 확인한다.
        pane.rect = (0, 0, 90, 30)
        cache = pane._row_cache
        assert cache is not None

        def feed(mark):
            pane.feed(b"\x1b[H" + mark)
            return pane.screen.dirty.copy()

        async def read_preview(mark, dirty_rows):
            msg = await _read_until(reader, lambda m: m["t"] == "tab_preview")
            assert (msg["wid"], msg["cols"], msg["rows"]) == (tab.wid, cols, rows)
            [item] = msg["panes"]
            rect = srv._content_rect((0, 0, cols, rows), srv.single_border,
                                     tab.window.border_status)[:4]
            assert (item["id"], item["x"], item["y"], item["w"], item["h"]) == (
                pane.id, *rect)
            assert len(item["rows"]) == 48
            assert "".join(run[0] for run in item["rows"][0]).startswith(mark)
            assert set(item) == {"id", "x", "y", "w", "h", "rows"}
            assert pane.dirty and pane.screen.dirty == dirty_rows
            assert pane._row_cache is cache and pane.rect == (0, 0, 90, 30)
            assert (pane.cols, pane.rows) == rect[2:]

        dirty_rows = feed(b"preview-first")
        await subscribe(tab.wid, True)
        await read_preview("preview-first", dirty_rows)
        first_at = client._preview_last_at
        await _check_no_preview(other_reader, other_writer)

        await subscribe(active_wid, False)
        await subscribe(active_wid, True)
        dirty_rows = feed(b"preview-next ")
        await read_preview("preview-next", dirty_rows)
        assert client._preview_last_at - first_at >= 0.25
        await _check_no_preview(other_reader, other_writer)

        # Wait for a completed flush after the preview throttle expires.
        preview_due = client._preview_last_at + 0.25
        assert await wait_for(lambda: flushed_at >= preview_due)
        await _check_no_preview(reader, writer)  # 변경 없는 화면
        await subscribe(tab.wid, False)
        await _check_no_preview(reader, writer)
        assert client.preview_wid is None
        fed_at = time.monotonic()
        feed(b"preview-off  ")
        assert await wait_for(lambda: flushed_at >= fed_at)
        await _check_no_preview(reader, writer)

        await subscribe(active_wid, True)
        await subscribe(tab.wid, 1)
        await _check_no_preview(reader, writer)
        assert client.preview_wid is None

        await subscribe(tab.wid, True)
        await _read_until(reader, lambda m: m["t"] == "tab_preview")
        srv.select_window(sess, tab.index)
        assert await wait_for(lambda: client.preview_wid is None)
        await _check_no_preview(reader, writer)
        assert client.preview_wid is None
    finally:
        for writer in writers:
            writer.close()
        await teardown(srv, task, sock)


async def test_tab_preview_rows_read_only():
    pane = Pane(-1, -1, 180, 55)
    pane.feed(b"\x1b[1;160HX\x1b[1;161HY\x1b[49;1HZ")
    dirty_rows = pane.screen.dirty.copy()
    buffer_rows = set(pane.screen.buffer)
    rows = pane.preview_rows(180, 55)
    assert len(rows) == 48
    assert "".join(run[0] for run in rows[0]) == " " * 159 + "X"
    assert set(pane.screen.buffer) == buffer_rows
    assert pane.screen.dirty == dirty_rows and pane.dirty
    assert pane._row_cache is None
    pane.feed(b"\x1b[2;160H" + "한".encode("utf-8"))
    assert "".join(run[0] for run in pane.preview_rows(180, 55)[1]) == " " * 159
