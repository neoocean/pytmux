"""전역 검색의 결과와 조각 경계에서 바뀌는 화면을 실제 패널 모델로 검증한다."""
import asyncio
from unittest.mock import AsyncMock, patch

import harness  # noqa: F401
from pytmuxlib import model, server
from pytmuxlib.model import ClientConn, Pane, Session, Tab, Window


async def _turns(n):
    """검색이 양보하는 자리까지만 밟는다 — 그 사이에 끼어드는 일이 시험의 자극이다."""
    for _ in range(n):
        await asyncio.sleep(0)


def _pane(*rows):
    pane = Pane(-1, -1, 32, 4, history_limit=1000)
    pane.feed(("\r\n".join(rows) + "\r\n").encode())
    return pane


def _setup(*panes):
    srv = server.Server.__new__(server.Server)
    sess = Session("s", panes[0])
    for i, pane in enumerate(panes[1:], 1):
        sess.tabs.append(Tab(i, str(i), Window(pane)))
    srv.buffers = []
    return srv, sess


def _old_result(sess, query, limit, per_pane):
    out = dict(items=[], panes=0, truncated=False, capped_panes=0,
               cap=limit, per_pane=per_pane)
    rx = model.compile_search(query)[0]
    for widx, tab in enumerate(sess.tabs):
        for pane in tab.window.panes():
            screen = pane.screen
            rows = list(screen.history.top) + [screen.buffer[y] for y in range(screen.lines)]
            out["panes"] += 1
            hits = 0
            for i, row in enumerate(rows):
                text = model.line_text(row, 0, screen.columns - 1).rstrip()
                if model.search_spans(rx, text):
                    if hits == per_pane:
                        out["capped_panes"] += 1
                        break
                    out["items"].append(dict(win=widx, wid=tab.wid, tab=tab.name,
                                             pane=pane.id, title=pane.title,
                                             line=i, text=text.strip()[:200]))
                    hits += 1
                    if len(out["items"]) == limit:
                        out["truncated"] = True
                        return out
    return out


async def test_search_results_equal_old_scan():
    first = _pane("  한글 한글", "", "İ ı", "MiXeD mixed", "한글", "e\u0301")
    second = _pane("한글 mixed", "", "🦊", "i", "end")
    srv, sess = _setup(first, second)
    for q in ("한글", "i", "mIxEd", "re:^|i", "re:.*", "re:^$", "🦊", "없는 글"):
        for limit, per_pane in ((1, 1), (8, 1), (200, 20)):
            assert await srv.search_all_panes(sess, q, limit, per_pane) == _old_result(
                sess, q, limit, per_pane)


async def test_first_match_reads_one_row():
    pane = _pane("needle", *(["later"] * 600))
    srv, sess = _setup(pane)
    with patch.object(server, "_row_text", wraps=server._row_text) as read:
        result = await srv.search_all_panes(sess, "Needle", limit=1)
        assert result["items"][0]["line"] == 0 and read.call_count == 1
        read.reset_mock()
        srv.search_pane(sess, "LATER", "up")
        assert pane._match_abs is not None and read.call_count == 1


async def test_viewport_capture_never_reads_history():
    pane = _pane("옛줄", "1", "2", "3", "4", "끝")
    srv, sess = _setup(pane)
    hist = pane.screen.history
    cached = srv.capture_pane(sess, full=True)
    assert srv.buffers[0] == "옛줄\n1\n2\n3\n4\n끝" and cached == len(srv.buffers[0])

    class Unreadable:
        @property
        def top(self):
            raise AssertionError("화면 캡처가 이력을 읽었다")

    with patch.object(pane.screen, "history", Unreadable()):
        assert srv.capture_pane(sess) == 5
        assert srv.buffers[0] == "3\n4\n끝"


async def test_closed_pane_drops_partial_hits():
    p = _pane("hit", *(["filler"] * 650))
    srv, sess = _setup(p, _pane("other hit"))
    task = asyncio.create_task(srv.search_all_panes(sess, "hit"))
    await _turns(2)
    sess.tabs.pop(0)
    result = await task
    assert result == _old_result(sess, "hit", 200, 20)


async def test_closed_earlier_pane_releases_result_budget():
    srv, sess = _setup(_pane("hit"), _pane(*(["-"] * 600), "hit 2", "hit 3"))
    scan = asyncio.create_task(srv.search_all_panes(sess, "hit", limit=2))
    await _turns(3)
    sess.tabs.pop(0)
    assert await scan == _old_result(sess, "hit", 2, 20)


async def test_continuous_output_does_not_restart_search_forever():
    pane = _pane(*(["-"] * 950), "needle", *(["-"] * 52))
    srv, sess = _setup(pane)
    for scan in (srv.search_all_panes(sess, "needle"),
                 srv._cmd_search(None, sess, {"query": "needle", "direction": "down",
                                              "y0": 0, "y1": 1003})):
        for _ in range(40):
            try:
                scan.send(None)
            except StopIteration as done:
                if done.value is not None:
                    assert [hit["text"] for hit in done.value["items"]] == ["needle"]
                break
            pane.feed(b"new\r\n")
        else:
            scan.close()
            raise AssertionError("출력이 계속 들어오자 검색이 끝나지 않았다")
    line = pane.screen.history.top[pane._match_abs]
    assert model.line_text(line, 0, 31).rstrip() == "needle"


async def test_output_evicts_partial_hit_and_updates_line_number():
    p = _pane("old hit", *(["-"] * 999), "late hit", "b", "c")
    srv, sess = _setup(p)
    task = asyncio.create_task(srv.search_all_panes(sess, "hit"))
    await _turns(2)
    p.feed(b"x\r\ny\r\nnew hit\r\n")
    result = await task
    assert result == _old_result(sess, "hit", 200, 20)
    assert [i["text"] for i in result["items"]] == ["late hit", "new hit"]


async def test_new_search_and_disconnect_cancel_scan():
    p = _pane(*(["data"] * 850))
    srv, sess = _setup(p)
    client = ClientConn(None)
    srv.clients = [client]
    client.session = sess
    srv._send_to = AsyncMock()
    await srv._cmd_search_all(client, sess, {"query": "old"})
    old = client._search_task
    await _turns(2)
    await srv._cmd_search_all(client, sess, {"query": "data", "limit": 1})
    await client._search_task
    assert old.cancelled()
    assert [call.args[1]["query"] for call in srv._send_to.await_args_list] == ["data"]
    await srv._cmd_search_all(client, sess, {"query": "gone"})
    await _turns(2)
    srv.clients.remove(client)
    await asyncio.gather(client._search_task, return_exceptions=True)
    assert client._search_task.cancelled() and srv._send_to.await_count == 1


async def test_respawn_during_cached_scan_drops_the_old_shell():
    p = _pane("old hit", *(["-"] * 900))
    srv, sess = _setup(p)
    srv._pane_text_lines(p)          # 글 캐시가 있으면 처음부터 옛 시점을 훑는다
    task = asyncio.create_task(srv.search_all_panes(sess, "hit"))
    await _turns(2)
    p.reinit(-1, -1, 32, 4)
    p.feed(b"new hit\r\n")
    assert [i["text"] for i in (await task)["items"]] == ["new hit"]


def _drive(scan, step):
    for _ in range(60):
        try:
            scan.send(None)
        except StopIteration as done:
            return done.value
        step()
    scan.close()
    raise AssertionError("검색이 끝나지 않았다")


async def test_search_ends_while_screens_or_tabs_keep_changing():
    p = _pane(*(["hit"] + ["-"] * 900))
    srv, sess = _setup(p)
    screens = [p.screen, _pane(*(["-"] * 900)).screen]
    assert _drive(srv.search_all_panes(sess, "hit"),
                  lambda: setattr(p, "screen", screens[p.screen is screens[0]]))["items"] == []

    srv, sess = _setup(_pane("hit a"), _pane("hit b"), _pane("hit c"))
    found = _drive(srv.search_all_panes(sess, "hit"), lambda: sess.tabs.reverse())["items"]
    assert sorted(h["text"] for h in found) == ["hit a", "hit b", "hit c"]
    for hit in found:
        tab = sess.tabs[hit["win"]]
        assert tab.wid == hit["wid"] and tab.window.panes()[0].id == hit["pane"]


async def test_tabs_moved_and_moved_back_keep_their_own_numbers():
    srv, sess = _setup(_pane("hit a"), _pane("hit b"))
    result = _drive(srv.search_all_panes(sess, "hit"), sess.tabs.reverse)
    assert result == _old_result(sess, "hit", 200, 20)


async def test_search_ignores_panes_added_at_every_yield():
    srv, sess = _setup(_pane("hit"))

    def add():
        sess.tabs.insert(0, Tab(len(sess.tabs), "new", Window(_pane("new hit"))))

    result = _drive(srv.search_all_panes(sess, "hit"), add)
    assert result["panes"] == 1
    assert [(h["win"], h["text"]) for h in result["items"]] == [(len(sess.tabs) - 1, "hit")]


async def test_respawn_after_scan_replaces_earlier_hits():
    first, second = _pane("old hit"), _pane("other hit")
    srv, sess = _setup(first, second)
    entered, release = asyncio.Event(), asyncio.Event()
    scan = srv._search_scan_pane

    async def hold(sess, pane, *args, **kwargs):
        if pane is second:
            entered.set()
            await release.wait()
        return await scan(sess, pane, *args, **kwargs)

    srv._search_scan_pane = hold
    task = asyncio.create_task(srv.search_all_panes(sess, "hit"))
    await entered.wait()
    first.reinit(-1, -1, 32, 4)
    first.feed(b"new hit\r\n")
    release.set()
    assert await task == _old_result(sess, "hit", 200, 20)


async def test_screen_retry_limit_keeps_a_live_pane():
    pane = _pane("a hit")
    srv, sess = _setup(pane)
    screens = [pane.screen, _pane("b hit").screen]
    with patch.object(server, "_SEARCH_CHUNK", 1):
        result = _drive(srv.search_all_panes(sess, "hit"),
                        lambda: setattr(pane, "screen", screens[pane.screen is screens[0]]))
    assert result["panes"] == 1 and len(result["items"]) == 1
    assert result["items"][0]["text"] in ("a hit", "b hit")


async def test_panes_closed_one_after_another_leave_no_budget_or_counts():
    srv, sess = _setup(_pane("hit 1"), _pane("hit 2"), _pane("hit 3", "hit 4"))
    steps = iter(range(1, 60))

    def close_earlier():
        if next(steps) in (2, 4):
            sess.tabs.pop(0)

    result = _drive(srv.search_all_panes(sess, "hit", limit=2), close_earlier)
    assert len(sess.tabs) == 1 and result == _old_result(sess, "hit", 2, 20)
